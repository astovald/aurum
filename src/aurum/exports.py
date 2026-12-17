"""CSV exports for Power BI and spreadsheets.

Rules:
- An export covers exactly the scope of the screen it comes from, and its figures come
  from service.py, like the screen. export_manifest.json records the scope, the data
  version and the totals, so anybody can check the export against the screen.
- Text cells starting with = + - @ (or a tab / carriage return) are prefixed with a single
  quote, so that a spreadsheet never runs them as formulas (CSV/formula injection).
  Numbers are written as plain numbers and are never prefixed.
- UTF-8 with BOM, comma separator, dot as decimal separator, ISO dates (YYYY-MM-DD).
  Amounts are also given in integer cents, which no locale can misread.
"""

import csv
import hashlib
import io
import json
from dataclasses import asdict
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import Connection

from aurum import SYNTHETIC_DATA_NOTICE, service
from aurum.indicators import INDICATORS
from aurum.scope import ALL, Scope

_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value: object) -> object:
    """Neutralise text that a spreadsheet would execute as a formula."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal | int):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    text = str(value)
    return "'" + text if text.startswith(_FORMULA_START) else text


def to_csv(columns: list[str], rows: list[dict]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([safe_cell(row.get(column)) for column in columns])
    return buffer.getvalue()


PROJECT_COLUMNS = [
    "project_id",
    "project_name",
    "donor",
    "programme",
    "country",
    "sector",
    "currency",
    "budget",
    "retained",
    "balance",
    "overrun",
    "utilization_pct",
    "status",
    "budget_cents",
    "retained_cents",
]
EXPENSE_COLUMNS = [
    "row_id",
    "project_id",
    "reference",
    "expense_date",
    "supplier",
    "category",
    "amount",
    "amount_cents",
    "currency",
    "document_ref",
    "import_decision",
    "decision",
    "counted_in_totals",
    "file_name",
    "sheet_name",
    "row_number",
    "excel_location",
]
BUDGET_LINE_COLUMNS = [
    "project_id",
    "line_code",
    "label",
    "budget",
    "retained",
    "balance",
    "utilization_pct",
    "source",
]
EXCEPTION_COLUMNS = [
    "row_id",
    "project_id",
    "excel_location",
    "reference",
    "rule_code",
    "severity",
    "message",
    "observed",
    "import_decision",
    "decision",
    "reviewed",
    "effect_on_totals",
    "proposed_action",
]
IMPORT_COLUMNS = [
    "batch_id",
    "started_at",
    "file_id",
    "file_name",
    "project_id",
    "outcome",
    "outcome_code",
    "message",
    "sha256",
]
INDICATOR_COLUMNS = ["name", "definition", "formula", "unit", "implemented_in", "notes"]


def project_rows(conn: Connection, scope: Scope = ALL) -> list[dict]:
    return [p.model_dump() for p in service.portfolio(conn, scope).projects]


def expense_rows(conn: Connection, scope: Scope = ALL) -> list[dict]:
    return [e.model_dump() for e in service.expenses(conn, scope, limit=None)]


def budget_line_rows(conn: Connection, scope: Scope = ALL) -> list[dict]:
    rows = []
    for project in service.portfolio(conn, scope).projects:
        detail = service.project_detail(conn, project.project_id, scope)
        rows += [
            {"project_id": project.project_id, **line.model_dump()} for line in detail.budget_lines
        ]
    return rows


def exception_rows(conn: Connection, scope: Scope = ALL) -> list[dict]:
    return [e.model_dump() for e in service.exception_report(conn, scope).row_issues]


def import_rows(conn: Connection, scope: Scope = ALL) -> list[dict]:
    return [f.model_dump() for f in service.imports(conn)]


def indicator_rows(conn: Connection | None = None, scope: Scope = ALL) -> list[dict]:
    return [asdict(i) for i in INDICATORS]


# name -> (columns, row builder)
EXPORTS = {
    "projects": (PROJECT_COLUMNS, project_rows),
    "expenses": (EXPENSE_COLUMNS, expense_rows),
    "budget_lines": (BUDGET_LINE_COLUMNS, budget_line_rows),
    "exceptions": (EXCEPTION_COLUMNS, exception_rows),
    "imports": (IMPORT_COLUMNS, import_rows),
    "indicators": (INDICATOR_COLUMNS, indicator_rows),
}


def export_csv(conn: Connection, name: str, scope: Scope = ALL) -> str:
    """One export as CSV text (used by the dashboard download buttons and the API)."""
    columns, build = EXPORTS[name]
    return to_csv(columns, build(conn, scope))


def export_all(conn: Connection, out_dir: Path, scope: Scope = ALL) -> Path:
    """Write every CSV plus export_manifest.json into out_dir. Returns the manifest path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {}
    for name, (columns, build) in EXPORTS.items():
        rows = build(conn, scope)
        path = out_dir / f"{name}.csv"
        path.write_text(to_csv(columns, rows), encoding="utf-8-sig", newline="")
        files[path.name] = {
            "rows": len(rows),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    summary = service.portfolio(conn, scope)
    manifest = {
        "notice": SYNTHETIC_DATA_NOTICE,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "data_version": summary.data_version,
        "scope": summary.scope.model_dump(),
        "totals": [t.model_dump(mode="json") for t in summary.totals],
        "files": files,
        "format": "UTF-8 with BOM, comma separator, dot decimal, ISO dates; amounts also "
        "in integer cents; text starting with = + - @ prefixed with '",
    }
    path = out_dir / "export_manifest.json"
    path.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return path
