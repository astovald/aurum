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
    EXPENSE_COLUMNS,
    EXPENSES_SHEET,
    PROJECT_FIELDS,
    PROJECT_SHEET,
    normalize_header,
)

ACCEPTED_SUFFIX = ".xlsx"
MAX_FILE_BYTES = 20 * 1024 * 1024  # 20 MB on disk
MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024  # protects against zip bombs
MAX_EXPENSE_ROWS = 100_000  # with money.MAX_ABS_AMOUNT_CENTS, sums stay < 2**63
MAX_COLUMNS = 50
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
    header: str  # normalised header, "" when the column has no header
    value: object  # value as last calculated by Excel
    formula: str | None = None  # formula text, when the cell holds a formula


@dataclass(frozen=True)
class SourceRow:
    sheet: str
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


@dataclass
class ParsedWorkbook:
    project_values: dict[str, object]
    project_cells: dict[str, str]  # field -> cell coordinate, e.g. "B10"
    rows_in_sheet: int = 0  # data rows of the Expenses sheet, as Excel reports them
    expense_rows: list[SourceRow] = field(default_factory=list)


def check_file(file_name: str, data: bytes) -> None:
    """File-level checks done before any parsing."""
    if file_name.startswith("~$"):
        raise WorkbookError("EXCEL_LOCK_FILE", "temporary Excel lock file, not a workbook")
    if not file_name.lower().endswith(ACCEPTED_SUFFIX):
        raise WorkbookError(
            "UNSUPPORTED_FILE_TYPE", f"only {ACCEPTED_SUFFIX} files are imported: {file_name}"
        )
    if len(data) > MAX_FILE_BYTES:
        raise WorkbookError("FILE_TOO_LARGE", f"file larger than {MAX_FILE_BYTES} bytes")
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
        for sheet in (PROJECT_SHEET, EXPENSES_SHEET):
            if sheet not in values_book.sheetnames:
                raise WorkbookError("MISSING_SHEET", f"sheet '{sheet}' not found")
        values, cells = _read_project_sheet(values_book[PROJECT_SHEET])
        parsed = ParsedWorkbook(project_values=values, project_cells=cells)
        _read_expense_sheet(values_book[EXPENSES_SHEET], formulas_book[EXPENSES_SHEET], parsed)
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


def _read_project_sheet(sheet) -> tuple[dict[str, object], dict[str, str]]:
    values: dict[str, object] = {}
    cells: dict[str, str] = {}
    for row_number, (key_cell, value_cell) in enumerate(
        sheet.iter_rows(min_row=2, max_col=2), start=2
    ):
        key = normalize_header(key_cell.value)
        if key in PROJECT_FIELDS:
            if key in values:
                raise WorkbookError("DUPLICATE_PROJECT_FIELD", f"field '{key}' appears twice")
            values[key] = value_cell.value
            cells[key] = f"B{row_number}"
    missing = [name for name in PROJECT_FIELDS if _is_blank(values.get(name))]
    if missing:
        raise WorkbookError(
            "MISSING_PROJECT_FIELD", f"missing project field(s): {', '.join(missing)}"
        )
    return values, cells


def _read_expense_sheet(values_sheet, formulas_sheet, parsed: ParsedWorkbook) -> None:
    width = values_sheet.max_column
    parsed.rows_in_sheet = max(0, values_sheet.max_row - 1)
    if width > MAX_COLUMNS:
        raise WorkbookError("TOO_MANY_COLUMNS", f"more than {MAX_COLUMNS} columns")
    if parsed.rows_in_sheet > MAX_EXPENSE_ROWS:
        raise WorkbookError("TOO_MANY_ROWS", f"more than {MAX_EXPENSE_ROWS} expense rows")
    headers = _read_headers(values_sheet, width)

    rows = zip(
        values_sheet.iter_rows(min_row=2, max_col=width),
        formulas_sheet.iter_rows(min_row=2, max_col=width),
        strict=True,
    )
    for row_number, (value_cells, formula_cells) in enumerate(rows, start=2):
        cells = tuple(
            SourceCell(
                column=get_column_letter(index + 1),
                header=headers[index],
                value=value_cell.value,
                formula=_formula_text(formula_cell),
            )
            for index, (value_cell, formula_cell) in enumerate(
                zip(value_cells, formula_cells, strict=True)
            )
        )
        hidden = bool(values_sheet.row_dimensions[row_number].hidden)
        parsed.expense_rows.append(SourceRow(EXPENSES_SHEET, row_number, cells, hidden))


def _read_headers(sheet, width: int) -> list[str]:
    header_row = next(sheet.iter_rows(min_row=1, max_row=1, max_col=width), ())
    headers = [normalize_header(cell.value) for cell in header_row]
    missing = [name for name in EXPENSE_COLUMNS if name not in headers]
    if missing:
        raise WorkbookError(
            "MISSING_EXPENSE_COLUMN", f"missing expense column(s): {', '.join(missing)}"
        )
    named = [h for h in headers if h]
    if len(set(named)) != len(named):
        raise WorkbookError("DUPLICATE_EXPENSE_COLUMN", "a column header appears twice")
    return headers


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
