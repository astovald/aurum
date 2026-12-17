"""Read a project workbook into plain Python values, keeping the exact source position.

Safety rules:
- The file is read from bytes in memory: the source file is never opened for writing.
- Only .xlsx is accepted. Macro-enabled files and Excel lock files are refused;
  openpyxl never runs macros anyway.
- Size limits protect the import from oversized or malicious files.
- Cell values are untrusted data. Nothing read here is ever executed or interpreted
  as an instruction.
"""

import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from aurum.workbook_format import (
    BUDGET_COLUMN_ALIASES,
    BUDGET_COLUMNS,
    BUDGET_SHEET,
    EXPENSE_COLUMN_ALIASES,
    EXPENSE_COLUMNS,
    EXPENSES_SHEET,
    HEADER_SEARCH_ROWS,
    PROJECT_FIELD_ALIASES,
    PROJECT_FIELDS,
    PROJECT_SHEET,
    canonical_name,
    matching_sheet_names,
    normalize_header,
)

ACCEPTED_SUFFIX = ".xlsx"
MAX_FILE_BYTES = 20 * 1024 * 1024  # 20 MB on disk
MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024  # protects against zip bombs
MAX_EXPENSE_ROWS = 100_000  # with money.MAX_ABS_AMOUNT_CENTS, sums stay < 2**63
MAX_COLUMNS = 50
MAX_BUDGET_LINES = 500
_ISO_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


class WorkbookError(ValueError):
    """The file as a whole cannot be imported (blocking, file level)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SourceCell:
    column: str  # Excel column letter, e.g. "E"
    header: str  # canonical name ("amount"), "" when the header is not recognised
    value: object  # value as last calculated by Excel
    formula: str | None = None  # formula text, when the cell holds a formula
    source_header: str = ""  # header text exactly as written in the workbook


@dataclass(frozen=True)
class SourceRow:
    sheet: str  # sheet name as written in the workbook
    row_number: int  # Excel row number as shown in Excel (1-based)
    cells: tuple[SourceCell, ...]
    hidden: bool = False

    def cell(self, header: str) -> SourceCell | None:
        for cell in self.cells:
            if cell.header == header:
                return cell
        return None

    def value(self, header: str) -> object:
        cell = self.cell(header)
        return None if cell is None else cell.value

    def is_empty(self) -> bool:
        return all(_is_blank(c.value) and c.formula is None for c in self.cells)


@dataclass(frozen=True)
class HeaderRow:
    """Where the header was found and how each column was understood."""

    row_number: int
    canonical: list[str]  # per column, "" when not recognised
    original: list[str]  # per column, the text as written

    def column_map(self) -> dict[str, dict[str, str]]:
        """{'amount': {'column': 'E', 'header': 'Montant (EUR)'}, ...} for traceability."""
        return {
            name: {"column": get_column_letter(index + 1), "header": self.original[index]}
            for index, name in enumerate(self.canonical)
            if name
        }


@dataclass
class ParsedWorkbook:
    project_values: dict[str, object]
    project_cells: dict[str, str]  # field -> "Sheet!B10"
    expense_sheet: str = EXPENSES_SHEET
    header: HeaderRow | None = None
    rows_in_sheet: int = 0  # data rows below the header, as Excel reports them
    expense_rows: list[SourceRow] = field(default_factory=list)
    budget_lines: list[SourceRow] | None = None  # None when there is no Budget sheet
    ignored_sheets: list[str] = field(default_factory=list)  # sheets AURUM did not read


def precheck_file(file_name: str, size_bytes: int) -> None:
    """Checks on the name and size only, before the file is read."""
    if file_name.startswith("~$"):
        raise WorkbookError("EXCEL_LOCK_FILE", "temporary Excel lock file, not a workbook")
    if not file_name.lower().endswith(ACCEPTED_SUFFIX):
        raise WorkbookError(
            "UNSUPPORTED_FILE_TYPE", f"only {ACCEPTED_SUFFIX} files are imported: {file_name}"
        )
    if size_bytes > MAX_FILE_BYTES:
        raise WorkbookError("FILE_TOO_LARGE", f"file larger than {MAX_FILE_BYTES} bytes")


def check_file(file_name: str, data: bytes) -> None:
    """File-level checks done before any parsing."""
    precheck_file(file_name, len(data))
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
    except zipfile.BadZipFile as exc:
        raise WorkbookError("NOT_AN_XLSX", "file is not a valid .xlsx archive") from exc
    if any(e.filename.lower().endswith("vbaproject.bin") for e in entries):
        raise WorkbookError("MACRO_CONTENT_REFUSED", "workbook contains a macro project")
    if sum(e.file_size for e in entries) > MAX_UNCOMPRESSED_BYTES:
        raise WorkbookError("FILE_TOO_LARGE", "uncompressed content is too large")


def read_workbook(file_name: str, data: bytes) -> ParsedWorkbook:
    """Parse workbook bytes. Raises WorkbookError for file-level problems.

    The workbook is opened twice: once for the values Excel last calculated, once for
    the formula texts, so that a formula without a calculated value is never mistaken
    for an empty cell.
    """
    check_file(file_name, data)
    values_book = _open(data, data_only=True)
    formulas_book = _open(data, data_only=False)
    try:
        project_name = _sheet_name(values_book, PROJECT_SHEET, required=True)
        expense_name = _sheet_name(values_book, EXPENSES_SHEET, required=True)
        budget_name = _sheet_name(values_book, BUDGET_SHEET, required=False)
        values, cells = _read_project_sheet(values_book[project_name], formulas_book[project_name])
        parsed = ParsedWorkbook(
            project_values=values, project_cells=cells, expense_sheet=expense_name
        )
        used = {project_name, expense_name, budget_name}
        parsed.ignored_sheets = [n for n in values_book.sheetnames if n not in used]
        _read_expense_sheet(values_book[expense_name], formulas_book[expense_name], parsed)
        if budget_name is not None:
            parsed.budget_lines = _read_budget_sheet(values_book[budget_name])
        return parsed
    finally:
        values_book.close()
        formulas_book.close()


def _open(data: bytes, data_only: bool):
    try:
        return load_workbook(
            io.BytesIO(data),
            read_only=False,
            data_only=data_only,
            keep_vba=False,
            keep_links=False,
        )
    except Exception as exc:  # openpyxl raises many different exception types
        raise WorkbookError("UNREADABLE_WORKBOOK", f"cannot open workbook: {exc}") from exc


def _sheet_name(workbook, canonical: str, required: bool) -> str | None:
    names = matching_sheet_names(workbook.sheetnames, canonical)
    if len(names) > 1:
        raise WorkbookError("AMBIGUOUS_SHEET", f"several sheets match '{canonical}': {names}")
    if not names and required:
        raise WorkbookError("MISSING_SHEET", f"no sheet named like '{canonical}'")
    return names[0] if names else None


def _read_project_sheet(sheet, formulas_sheet) -> tuple[dict[str, object], dict[str, str]]:
    values: dict[str, object] = {}
    cells: dict[str, str] = {}
    for row_number, (key_cell, value_cell) in enumerate(sheet.iter_rows(max_col=2), start=1):
        key = canonical_name(normalize_header(key_cell.value), PROJECT_FIELD_ALIASES)
        if key is None:
            continue
        if key in values:
            raise WorkbookError("DUPLICATE_PROJECT_FIELD", f"field '{key}' appears twice")
        formula = _formula_text(formulas_sheet.cell(row=row_number, column=2))
        if value_cell.value is None and formula:
            raise WorkbookError(
                "UNCALCULATED_FORMULA",
                f"{sheet.title}!B{row_number} ({key}) is a formula without a calculated "
                f"value ({formula}): open and save the file in Excel",
            )
        values[key] = value_cell.value
        cells[key] = f"{sheet.title}!B{row_number}"
    missing = [name for name in PROJECT_FIELDS if _is_blank(values.get(name))]
    if missing:
        raise WorkbookError(
            "MISSING_PROJECT_FIELD", f"missing project field(s): {', '.join(missing)}"
        )
    return values, cells


def _read_expense_sheet(values_sheet, formulas_sheet, parsed: ParsedWorkbook) -> None:
    width = values_sheet.max_column
    if width > MAX_COLUMNS:
        raise WorkbookError("TOO_MANY_COLUMNS", f"more than {MAX_COLUMNS} columns")
    if values_sheet.max_row > MAX_EXPENSE_ROWS + HEADER_SEARCH_ROWS:
        raise WorkbookError("TOO_MANY_ROWS", f"more than {MAX_EXPENSE_ROWS} expense rows")
    header = find_header(
        values_sheet, width, EXPENSE_COLUMN_ALIASES, EXPENSE_COLUMNS, "MISSING_EXPENSE_COLUMN"
    )
    parsed.header = header
    parsed.rows_in_sheet = max(0, values_sheet.max_row - header.row_number)
    first = header.row_number + 1
    rows = zip(
        values_sheet.iter_rows(min_row=first, max_col=width),
        formulas_sheet.iter_rows(min_row=first, max_col=width),
        strict=True,
    )
    for row_number, (value_cells, formula_cells) in enumerate(rows, start=first):
        cells = tuple(
            SourceCell(
                column=get_column_letter(index + 1),
                header=header.canonical[index],
                value=value_cell.value,
                formula=_formula_text(formula_cell),
                source_header=header.original[index],
            )
            for index, (value_cell, formula_cell) in enumerate(
                zip(value_cells, formula_cells, strict=True)
            )
        )
        hidden = bool(values_sheet.row_dimensions[row_number].hidden)
        parsed.expense_rows.append(SourceRow(values_sheet.title, row_number, cells, hidden))


def _read_budget_sheet(sheet) -> list[SourceRow]:
    width = min(sheet.max_column, MAX_COLUMNS)
    header = find_header(
        sheet, width, BUDGET_COLUMN_ALIASES, BUDGET_COLUMNS, "MISSING_BUDGET_COLUMN"
    )
    lines = []
    for row_number, row in enumerate(
        sheet.iter_rows(min_row=header.row_number + 1, max_col=width),
        start=header.row_number + 1,
    ):
        cells = tuple(
            SourceCell(
                get_column_letter(i + 1),
                header.canonical[i],
                cell.value,
                source_header=header.original[i],
            )
            for i, cell in enumerate(row)
        )
        source = SourceRow(sheet.title, row_number, cells)
        if not source.is_empty():
            lines.append(source)
        if len(lines) > MAX_BUDGET_LINES:
            raise WorkbookError("TOO_MANY_ROWS", f"more than {MAX_BUDGET_LINES} budget lines")
    return lines


def find_header(sheet, width, aliases, required, missing_code: str) -> HeaderRow:
    """First row (among the first HEADER_SEARCH_ROWS) holding every required column."""
    best_missing: list[str] = list(required)
    for row_number, row in enumerate(
        sheet.iter_rows(min_row=1, max_row=HEADER_SEARCH_ROWS, max_col=width), start=1
    ):
        original = [as_text(cell.value) for cell in row]
        canonical = [canonical_name(normalize_header(text), aliases) or "" for text in original]
        recognised = [name for name in canonical if name]
        if len(set(recognised)) != len(recognised):
            duplicates = sorted({n for n in recognised if recognised.count(n) > 1})
            raise WorkbookError(
                "AMBIGUOUS_COLUMN",
                f"row {row_number}: several columns mean {', '.join(duplicates)}",
            )
        missing = [name for name in required if name not in recognised]
        if not missing:
            return HeaderRow(row_number, canonical, original)
        if len(missing) < len(best_missing):
            best_missing = missing
    raise WorkbookError(
        missing_code,
        f"no header row with all required columns in the first {HEADER_SEARCH_ROWS} rows; "
        f"missing: {', '.join(best_missing)}",
    )


def _formula_text(cell) -> str | None:
    if getattr(cell, "data_type", None) != "f":
        return None
    value = cell.value
    return str(getattr(value, "text", value))  # ArrayFormula objects keep text in .text


def _is_blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def as_date(value: object) -> date | None:
    """Excel date cell -> date. Text is accepted only as 'YYYY-MM-DD'. Else None."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and _ISO_DATE.match(value.strip()):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def as_text(value: object) -> str:
    """Cell value -> stripped text ('' for empty cells)."""
    if value is None:
        return ""
    return str(value).strip()
