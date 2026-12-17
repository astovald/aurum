"""Compare a workbook with the active version of its project, without importing anything.

Used before a deliberate replacement (`aurum import --replace`): the reviewer sees which
rows were added, removed or changed, how the project metadata and budget lines change,
how the retained total would move, and which human reviews would no longer apply.

Matching rules (explained in the output):
- rows with a reference are matched by reference (letter case and spacing ignored) and by
  occurrence: the 2nd row with reference R in the old file is compared with the 2nd row
  with R in the new file, so duplicates and reused references are never hidden;
- rows without reference are matched by content (date, supplier, amount, document);
  unmatched ones are listed as added or removed;
- empty rows are ignored.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import Connection, func, select

from aurum import db
from aurum.finance import load_project_financials
from aurum.importer import LoadedFile, load_file
from aurum.money import format_amount
from aurum.rules import Decision, ProjectContext, check_rows, comparison_key

COMPARED_FIELDS = (
    "expense_date",
    "supplier",
    "category",
    "amount_cents",
    "currency",
    "document_ref",
    "decision",
)
PROJECT_FIELDS = (
    "project_name",
    "donor",
    "programme",
    "country",
    "sector",
    "start_date",
    "end_date",
    "approved_budget_cents",
    "currency",
)


@dataclass
class RowChange:
    reference: str
    kind: str  # added | removed | changed
    details: list[str] = field(default_factory=list)


@dataclass
class Comparison:
    file_name: str
    project_id: str | None
    status: str  # error | new_project | identical | different
    message: str = ""
    budget_before: int | None = None
    budget_after: int | None = None
    retained_before: int | None = None  # active version, after human reviews
    retained_after: int | None = None  # new version, import decisions (no review yet)
    changes: list[RowChange] = field(default_factory=list)
    project_changes: list[str] = field(default_factory=list)
    budget_line_changes: list[str] = field(default_factory=list)
    reviews_dropped: int = 0  # reviews on the active version that a replacement would drop


def compare_with_active(conn: Connection, path: Path) -> Comparison:
    item = load_file(path)
    if item.error is not None:
        return Comparison(path.name, None, "error", f"{item.error.code}: {item.error.message}")
    project_id = item.project_id
    active = conn.execute(
        select(db.project.c.active_file_id, db.source_file.c.sha256)
        .join(db.source_file, db.source_file.c.id == db.project.c.active_file_id)
        .where(db.project.c.project_id == project_id)
    ).first()
    if active is None:
        return Comparison(path.name, project_id, "new_project", "no active version yet")
    if active.sha256 == item.sha256:
        return Comparison(path.name, project_id, "identical", "same bytes as the active version")

    file_id = active.active_file_id
    current = next(p for p in load_project_financials(conn) if p.project_id == project_id)
    new_rows = _checked_rows(item)
    return Comparison(
        path.name,
        project_id,
        "different",
        budget_before=current.budget_cents,
        budget_after=item.project["approved_budget_cents"],
        retained_before=current.retained_cents,
        retained_after=sum(
            r["amount_cents"] or 0
            for r in new_rows
            if r["decision"] == Decision.ACCEPTED.value
            and r["currency"] == item.project["currency"]
        ),
        changes=_row_changes(_stored_rows(conn, file_id), new_rows),
        project_changes=_project_changes(conn, file_id, item),
        budget_line_changes=_budget_line_changes(conn, file_id, item),
        reviews_dropped=_review_count(conn, file_id),
    )


def _checked_rows(item: LoadedFile) -> list[dict]:
    lines = item.budget_lines  # validated by load_file; None = no Budget sheet
    keys = None if lines is None else frozenset(comparison_key(x["line_code"]) for x in lines)
    context = ProjectContext(
        item.project_id,
        item.project["currency"],
        item.project["start_date"],
        item.project["end_date"],
        keys,
    )
    return [
        {
            "expense_date": row.expense_date,
            "supplier": row.supplier or None,
            "category": row.category or None,
            "amount_cents": row.amount_cents,
            "currency": row.currency or None,
            "document_ref": row.document_ref or None,
            "decision": row.decision.value,
            "reference": row.reference,
        }
        for row in check_rows(item.parsed.expense_rows, context)
        if row.decision is not Decision.EMPTY
    ]


def _stored_rows(conn: Connection, file_id: int) -> list[dict]:
    r = db.expense_row.c
    query = (
        select(db.expense_row)
        .where(r.file_id == file_id, r.decision != Decision.EMPTY.value)
        .order_by(r.row_number)
    )
    return [
        {
            "expense_date": row.expense_date,
            "supplier": row.supplier,
            "category": row.category,
            "amount_cents": row.amount_cents,
            "currency": row.currency,
            "document_ref": row.document_ref,
            "decision": row.decision,
            "reference": row.reference or "",
        }
        for row in conn.execute(query)
    ]


def _keyed(rows: list[dict]) -> dict[tuple, dict]:
    """(reference key, occurrence) for rows with a reference; (content, occurrence) else."""
    seen: dict[tuple, int] = defaultdict(int)
    keyed = {}
    for row in rows:
        reference = comparison_key(row["reference"] or "")
        base = (
            ("ref", reference)
            if reference
            else (
                "content",
                row["expense_date"],
                comparison_key(row["supplier"] or ""),
                row["amount_cents"],
                comparison_key(row["document_ref"] or ""),
            )
        )
        seen[base] += 1
        keyed[(*base, seen[base])] = row
    return keyed


def _label(key: tuple, row: dict) -> str:
    occurrence = f" (occurrence {key[-1]})" if key[-1] > 1 else ""
    name = row["reference"] or f"row without reference dated {row['expense_date']}"
    return f"{name}{occurrence}"


def _row_changes(before: list[dict], after: list[dict]) -> list[RowChange]:
    old, new = _keyed(before), _keyed(after)
    changes = []
    for key in sorted(old.keys() | new.keys(), key=str):
        if key not in old:
            changes.append(RowChange(_label(key, new[key]), "added"))
        elif key not in new:
            changes.append(RowChange(_label(key, old[key]), "removed"))
        else:
            details = [
                f"{name}: {old[key][name]!s} -> {new[key][name]!s}"
                for name in COMPARED_FIELDS
                if old[key][name] != new[key][name]
            ]
            if details:
                changes.append(RowChange(_label(key, new[key]), "changed", details))
    return changes


def _project_changes(conn: Connection, file_id: int, item: LoadedFile) -> list[str]:
    version = conn.execute(
        select(db.project_version).where(db.project_version.c.file_id == file_id)
    ).first()
    return [
        f"{name}: {getattr(version, name)!s} -> {item.project[name]!s}"
        for name in PROJECT_FIELDS
        if getattr(version, name) != item.project[name]
    ]


def _budget_line_changes(conn: Connection, file_id: int, item: LoadedFile) -> list[str]:
    old = {
        comparison_key(line.line_code): (line.line_code, line.amount_cents)
        for line in conn.execute(select(db.budget_line).where(db.budget_line.c.file_id == file_id))
    }
    new = {
        comparison_key(x["line_code"]): (x["line_code"], x["amount_cents"])
        for x in item.budget_lines or []
    }
    changes = []
    for key in sorted(old.keys() | new.keys()):
        if key not in old:
            changes.append(f"line {new[key][0]} added ({format_amount(new[key][1])})")
        elif key not in new:
            changes.append(f"line {old[key][0]} removed ({format_amount(old[key][1])})")
        elif old[key][1] != new[key][1]:
            changes.append(
                f"line {new[key][0]}: {format_amount(old[key][1])} -> {format_amount(new[key][1])}"
            )
    return changes


def _review_count(conn: Connection, file_id: int) -> int:
    return conn.execute(
        select(func.count())
        .select_from(db.row_review)
        .join(db.expense_row, db.expense_row.c.id == db.row_review.c.expense_row_id)
        .where(db.expense_row.c.file_id == file_id)
    ).scalar()
