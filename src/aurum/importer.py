"""Import workbooks into SQLite with full provenance.

For each file the importer records one explicit outcome (see Outcome below).
Source files are read once into memory and never written to.

Steps of a batch:
1. load every file: read bytes, hash, parse, validate the Project sheet;
2. refuse ambiguity: two different versions of one project in the same batch;
3. store each file in its own transaction. If anything unexpected happens, the file is
   still recorded as rejected and the other files of the batch go on.
"""

import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path

from sqlalchemy import Connection, Engine, insert, select, update

from aurum import db
from aurum.excel_reader import (
    ParsedWorkbook,
    WorkbookError,
    as_date,
    as_text,
    precheck_file,
    read_workbook,
)
from aurum.money import AmountError, format_money, parse_amount_cents
from aurum.rules import (
    SUPPORTED_CURRENCIES,
    CheckedRow,
    ProjectContext,
    check_rows,
    comparison_key,
)

_PROJECT_ID = re.compile(r"^[A-Z0-9][A-Z0-9._-]{0,39}$")


class Outcome(StrEnum):
    IMPORTED = "imported"  # first version of a project; its rows now feed the totals
    UNCHANGED = "unchanged"  # byte-identical to the active version: nothing added
    CONFLICT = "conflict"  # a different version exists, or several in one batch: no change
    REPLACEMENT = "replacement"  # deliberately replaced the active version (logged reason)
    REJECTED = "rejected"  # the file itself cannot be imported


@dataclass(frozen=True)
class FileResult:
    file_id: int
    file_name: str
    project_id: str | None
    outcome: Outcome
    code: str | None
    message: str


@dataclass
class BatchResult:
    batch_id: int
    files: list[FileResult] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # sub-folders, not imported


@dataclass(frozen=True)
class ReplacementRequest:
    """A deliberate, documented decision to replace the active version of projects."""

    reason: str

    def __post_init__(self):
        if not self.reason.strip():
            raise ValueError("a replacement needs a non-empty reason")


@dataclass
class LoadedFile:
    """One file after step 1: either parsed (parsed + project) or in error."""

    path: Path
    sha256: str | None = None
    size_bytes: int | None = None
    parsed: ParsedWorkbook | None = None
    project: dict | None = None
    budget_lines: list[dict] | None = None  # None when the workbook has no Budget sheet
    error: WorkbookError | None = None

    @property
    def project_id(self) -> str | None:
        return None if self.project is None else self.project["project_id"]


def import_paths(
    engine: Engine,
    paths: list[Path],
    operator: str,
    replacement: ReplacementRequest | None = None,
) -> BatchResult:
    """Import files and folders (a folder's files are taken in name order)."""
    files, skipped = _expand(paths)
    result = BatchResult(batch_id=_create_batch(engine, paths, operator), skipped=skipped)
    loaded = [load_file(path) for path in files]
    ambiguous = _projects_with_several_versions(loaded)
    for item in loaded:
        result.files.append(
            _import_safely(engine, result.batch_id, item, operator, replacement, ambiguous)
        )
    return result


def _expand(paths: list[Path]) -> tuple[list[Path], list[str]]:
    files: list[Path] = []
    skipped: list[str] = []
    for path in paths:
        if not path.is_dir():
            files.append(path)
            continue
        for child in sorted(path.iterdir()):
            if child.is_file():
                files.append(child)
            else:
                skipped.append(f"{child} (sub-folder, not imported)")
    return files, skipped


def _create_batch(engine: Engine, paths: list[Path], operator: str) -> int:
    with engine.begin() as conn:
        return conn.execute(
            insert(db.import_batch).values(
                started_at=_now(), source="; ".join(str(p) for p in paths), operator=operator
            )
        ).inserted_primary_key[0]


# --- Step 1: load ----------------------------------------------------------------------


def load_file(path: Path) -> LoadedFile:
    """Read, hash and parse one file. Never raises: problems become item.error."""
    item = LoadedFile(path)
    try:
        # Cheap checks first, without reading the content: a folder may hold large or
        # unrelated files, which are recorded as rejected but never loaded in memory.
        precheck_file(path.name, path.stat().st_size)
    except WorkbookError as exc:
        item.error = exc
        return item
    except OSError as exc:
        item.error = WorkbookError("FILE_UNREADABLE", f"cannot read file: {exc}")
        return item
    try:
        data = path.read_bytes()
    except OSError as exc:
        item.error = WorkbookError("FILE_UNREADABLE", f"cannot read file: {exc}")
        return item
    item.sha256, item.size_bytes = hashlib.sha256(data).hexdigest(), len(data)
    try:
        item.parsed = read_workbook(path.name, data)
        item.project = parse_project(item.parsed)
        item.budget_lines = parse_budget_lines(item.parsed, item.project)
    except WorkbookError as exc:
        item.error = exc
    except Exception as exc:  # safety net: an unexpected parsing error rejects one file
        item.error = WorkbookError("UNREADABLE_WORKBOOK", f"{type(exc).__name__}: {exc}")
    return item


def parse_project(parsed: ParsedWorkbook) -> dict:
    """Validate the Project sheet. Any problem here blocks the whole file."""
    raw = parsed.project_values
    start, end = as_date(raw["start_date"]), as_date(raw["end_date"])
    if start is None or end is None or end < start:
        raise WorkbookError(
            "INVALID_PROJECT_DATES",
            f"invalid project period: {raw['start_date']!r} to {raw['end_date']!r}",
        )
    return {
        "project_id": normalize_project_id(raw["project_id"]),
        "project_name": as_text(raw["project_name"]),
        "donor": as_text(raw["donor"]),
        "programme": as_text(raw["programme"]),
        "country": as_text(raw["country"]),
        "sector": as_text(raw["sector"]),
        "start_date": start,
        "end_date": end,
        "approved_budget_cents": _parse_budget(raw["approved_budget"]),
        "currency": _parse_project_currency(raw["currency"]),
        "budget_cell": parsed.project_cells["approved_budget"],
    }


def normalize_project_id(value: object) -> str:
    """'agr-sn-001 ' -> 'AGR-SN-001'. Letter case never creates a second project."""
    project_id = as_text(value).upper()
    if not _PROJECT_ID.match(project_id):
        raise WorkbookError(
            "INVALID_PROJECT_ID",
            f"project_id must be 1-40 characters among A-Z 0-9 . _ - : {value!r}",
        )
    return project_id


def _parse_budget(value: object) -> int:
    try:
        cents = parse_amount_cents(value)
    except AmountError as exc:
        raise WorkbookError("INVALID_BUDGET", f"approved budget: {exc}") from exc
    if cents < 0:
        raise WorkbookError("INVALID_BUDGET", "approved budget is negative")
    return cents


def parse_budget_lines(parsed: ParsedWorkbook, project: dict) -> list[dict] | None:
    """Validate the optional Budget sheet. Its lines must add up to the approved budget,
    otherwise nobody can tell which figure is right: the whole file is rejected."""
    if parsed.budget_lines is None:
        return None
    lines, seen, stated_totals = [], set(), []
    for row in parsed.budget_lines:
        code = as_text(row.value("line_code"))
        where = f"{row.sheet}!row {row.row_number}"
        if comparison_key(code) in BUDGET_TOTAL_LABELS:
            stated_totals.append((where, row.value("amount")))  # checked below, not a line
            continue
        if not code:
            raise WorkbookError("INVALID_BUDGET_LINE", f"{where}: budget line without code")
        if comparison_key(code) in seen:
            raise WorkbookError("INVALID_BUDGET_LINE", f"{where}: line code {code!r} repeated")
        seen.add(comparison_key(code))
        amount = _parse_line_amount(row.value("amount"), where)
        lines.append(
            {
                "line_code": code,
                "label": as_text(row.value("label")),
                "amount_cents": amount,
                "sheet_name": row.sheet,
                "row_number": row.row_number,
            }
        )
    total = sum(line["amount_cents"] for line in lines)
    for where, value in stated_totals:
        if _parse_line_amount(value, where) != total:
            raise WorkbookError(
                "BUDGET_LINES_MISMATCH",
                f"{where}: the totals row says {as_text(value)} but the lines add up to "
                f"{format_money(total, project['currency'])}",
            )
    if total != project["approved_budget_cents"]:
        currency = project["currency"]
        raise WorkbookError(
            "BUDGET_LINES_MISMATCH",
            f"budget lines add up to {format_money(total, currency)} but the approved budget "
            f"is {format_money(project['approved_budget_cents'], currency)}",
        )
    return lines


BUDGET_TOTAL_LABELS = frozenset(
    {
        "total",
        "subtotal",
        "sub-total",
        "sous-total",
        "grand total",
        "total general",
        "total général",
        "totaux",
    }
)


def _parse_line_amount(value: object, where: str) -> int:
    try:
        cents = parse_amount_cents(value)
    except AmountError as exc:
        hint = " (empty: a formula never calculated?)" if value is None else ""
        raise WorkbookError(
            "INVALID_BUDGET_LINE", f"{where}: budget line amount: {exc}{hint}"
        ) from exc
    if cents < 0:
        raise WorkbookError("INVALID_BUDGET_LINE", f"{where}: negative budget line amount")
    return cents


def _parse_project_currency(value: object) -> str:
    currency = as_text(value).upper()
    if currency not in SUPPORTED_CURRENCIES:
        raise WorkbookError(
            "UNSUPPORTED_PROJECT_CURRENCY", f"project currency {currency!r} is not supported yet"
        )
    return currency


# --- Step 2: ambiguity check -------------------------------------------------------------


def _projects_with_several_versions(loaded: list[LoadedFile]) -> set[str]:
    """Projects that appear in the batch with different contents (different hashes)."""
    versions: dict[str, set[str]] = defaultdict(set)
    for item in loaded:
        if item.project_id is not None:
            versions[item.project_id].add(item.sha256)
    return {project_id for project_id, hashes in versions.items() if len(hashes) > 1}


# --- Step 3: store ------------------------------------------------------------------------


def _import_safely(
    engine: Engine,
    batch_id: int,
    item: LoadedFile,
    operator: str,
    replacement: ReplacementRequest | None,
    ambiguous: set[str],
) -> FileResult:
    try:
        with engine.begin() as conn:  # one transaction per file
            return _import_file(conn, batch_id, item, operator, replacement, ambiguous)
    except Exception as exc:  # safety net: the batch goes on, the failure is recorded
        with engine.begin() as conn:
            return _record_file(
                conn,
                batch_id,
                item,
                Outcome.REJECTED,
                "INTERNAL_ERROR",
                f"unexpected error, nothing stored: {type(exc).__name__}: {exc}",
            )


def _import_file(
    conn: Connection,
    batch_id: int,
    item: LoadedFile,
    operator: str,
    replacement: ReplacementRequest | None,
    ambiguous: set[str],
) -> FileResult:
    if item.error is not None:
        return _record_file(
            conn, batch_id, item, Outcome.REJECTED, item.error.code, item.error.message
        )
    if item.project_id in ambiguous:
        return _record_file(
            conn,
            batch_id,
            item,
            Outcome.CONFLICT,
            "SEVERAL_VERSIONS_IN_BATCH",
            "several different versions of this project in one batch; nothing changed. "
            "Import the right version alone.",
        )
    active = _active_version(conn, item.project_id)
    if active is None:
        return _import_first_version(conn, batch_id, item)
    if active.sha256 == item.sha256:
        return _record_file(
            conn,
            batch_id,
            item,
            Outcome.UNCHANGED,
            "SAME_AS_ACTIVE",
            "identical to the active version; nothing added",
            same_as_file_id=active.file_id,
        )
    if replacement is None:
        return _record_file(
            conn,
            batch_id,
            item,
            Outcome.CONFLICT,
            "DIFFERENT_VERSION",
            "a different version of this project is already active; nothing changed. "
            'Re-run with --replace --reason "..." to replace it deliberately.',
        )
    return _replace_active_version(conn, batch_id, item, active.file_id, operator, replacement)


def _active_version(conn: Connection, project_id: str):
    return conn.execute(
        select(db.project.c.active_file_id.label("file_id"), db.source_file.c.sha256)
        .join(db.source_file, db.source_file.c.id == db.project.c.active_file_id)
        .where(db.project.c.project_id == project_id)
    ).first()


def _import_first_version(conn: Connection, batch_id: int, item: LoadedFile) -> FileResult:
    result = _record_file(
        conn,
        batch_id,
        item,
        Outcome.IMPORTED,
        "FIRST_VERSION",
        "first version of this project" + _ignored_sheets_note(item),
    )
    _store_version(conn, result.file_id, item)
    conn.execute(
        insert(db.project).values(project_id=item.project_id, active_file_id=result.file_id)
    )
    return result


def _replace_active_version(
    conn: Connection,
    batch_id: int,
    item: LoadedFile,
    previous_file_id: int,
    operator: str,
    replacement: ReplacementRequest,
) -> FileResult:
    message = f"replaces file #{previous_file_id}: {replacement.reason.strip()}"
    message += _ignored_sheets_note(item)
    restored = _earlier_file_with_same_content(conn, item)
    if restored is not None:
        message += f" (same content as earlier file #{restored}: rollback)"
    result = _record_file(conn, batch_id, item, Outcome.REPLACEMENT, "REPLACED_ACTIVE", message)
    _store_version(conn, result.file_id, item)
    conn.execute(
        update(db.project)
        .where(db.project.c.project_id == item.project_id)
        .values(active_file_id=result.file_id)
    )
    conn.execute(
        insert(db.replacement).values(
            project_id=item.project_id,
            previous_file_id=previous_file_id,
            new_file_id=result.file_id,
            batch_id=batch_id,
            reason=replacement.reason.strip(),
            operator=operator,
            replaced_at=_now(),
        )
    )
    return result


def _earlier_file_with_same_content(conn: Connection, item: LoadedFile) -> int | None:
    return conn.execute(
        select(db.project_version.c.file_id)
        .join(db.source_file, db.source_file.c.id == db.project_version.c.file_id)
        .where(
            db.project_version.c.project_id == item.project_id,
            db.source_file.c.sha256 == item.sha256,
        )
        .order_by(db.project_version.c.file_id)
    ).scalar()


def _store_version(conn: Connection, file_id: int, item: LoadedFile) -> None:
    """Store the project metadata of this file version, then all its rows."""
    conn.execute(insert(db.project_version).values(file_id=file_id, **item.project))
    for line in item.budget_lines or []:
        conn.execute(insert(db.budget_line).values(file_id=file_id, **line))
    line_keys = None
    if item.budget_lines is not None:
        line_keys = frozenset(comparison_key(line["line_code"]) for line in item.budget_lines)
    context = ProjectContext(
        project_id=item.project["project_id"],
        currency=item.project["currency"],
        start_date=item.project["start_date"],
        end_date=item.project["end_date"],
        budget_line_keys=line_keys,
    )
    for row in check_rows(item.parsed.expense_rows, context):
        _store_row(conn, file_id, row)


def _store_row(conn: Connection, file_id: int, row: CheckedRow) -> None:
    row_id = conn.execute(
        insert(db.expense_row).values(
            file_id=file_id,
            sheet_name=row.source.sheet,
            row_number=row.source.row_number,
            raw_json=_raw_json(row),
            decision=row.decision.value,
            reference=row.reference or None,
            expense_date=row.expense_date,
            supplier=row.supplier or None,
            category=row.category or None,
            amount_cents=row.amount_cents,
            currency=row.currency or None,
            document_ref=row.document_ref or None,
            duplicate_of_row=row.duplicate_of_row,
        )
    ).inserted_primary_key[0]
    for issue in row.issues:
        conn.execute(
            insert(db.row_issue).values(
                expense_row_id=row_id,
                rule_code=issue.rule_code,
                severity=issue.severity.value,
                message=issue.message,
                observed=issue.observed,
            )
        )


def _raw_json(row: CheckedRow) -> str:
    """Original cells with their Excel column (and formula, if any), as JSON."""
    cells = []
    for cell in row.source.cells:
        entry = {
            "column": cell.column,
            "header": cell.source_header,
            "field": cell.header or None,
            "value": _json_value(cell.value),
        }
        if cell.formula is not None:
            entry["formula"] = cell.formula
        cells.append(entry)
    return json.dumps(cells, ensure_ascii=False)


def _json_value(value: object) -> object:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def _record_file(
    conn: Connection,
    batch_id: int,
    item: LoadedFile,
    outcome: Outcome,
    code: str,
    message: str,
    same_as_file_id: int | None = None,
) -> FileResult:
    file_id = conn.execute(
        insert(db.source_file).values(
            batch_id=batch_id,
            file_name=item.path.name,
            file_path=str(item.path),
            sha256=item.sha256,
            size_bytes=item.size_bytes,
            project_id=item.project_id,
            outcome=outcome.value,
            outcome_code=code,
            message=message,
            rows_in_sheet=None if item.parsed is None else item.parsed.rows_in_sheet,
            expense_sheet=None if item.parsed is None else item.parsed.expense_sheet,
            header_row=_header_row(item),
            column_map_json=_column_map_json(item),
            same_as_file_id=same_as_file_id,
        )
    ).inserted_primary_key[0]
    return FileResult(file_id, item.path.name, item.project_id, outcome, code, message)


def _ignored_sheets_note(item: LoadedFile) -> str:
    """Say which sheets were not read, so a misnamed Budget sheet cannot go unnoticed."""
    ignored = [] if item.parsed is None else item.parsed.ignored_sheets
    if not ignored:
        return ""
    return f"; sheets not read: {', '.join(ignored)}"


def _header_row(item: LoadedFile) -> int | None:
    header = None if item.parsed is None else item.parsed.header
    return None if header is None else header.row_number


def _column_map_json(item: LoadedFile) -> str | None:
    header = None if item.parsed is None else item.parsed.header
    return None if header is None else json.dumps(header.column_map(), ensure_ascii=False)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
