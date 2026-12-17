"""SQLite schema (SQLAlchemy Core). Money is always INTEGER cents.

History tables are append-only: import_batch, source_file, project_version,
budget_line, expense_row, row_issue, row_review and replacement are only ever inserted
into. The one mutable
value is project.active_file_id, which says which file version currently feeds the
totals; every change of that pointer is logged in the replacement table.

There is no migration tool yet: after a schema change, delete the local database file
and import again (all data is synthetic and reproducible).
"""

from pathlib import Path

from sqlalchemy import (
    Column,
    Date,
    Engine,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    event,
)

metadata = MetaData()

import_batch = Table(
    "import_batch",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("started_at", String, nullable=False),  # ISO 8601 UTC
    Column("source", Text, nullable=False),
    Column("operator", String, nullable=False),
)

source_file = Table(
    "source_file",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("batch_id", ForeignKey("import_batch.id"), nullable=False),
    Column("file_name", String, nullable=False),
    Column("file_path", Text, nullable=False),
    Column("sha256", String(64)),  # None only when the file could not be read at all
    Column("size_bytes", Integer),
    Column("project_id", String),  # None when the file could not be parsed
    # imported | replacement | unchanged | conflict | rejected
    Column("outcome", String, nullable=False),
    Column("outcome_code", String),
    Column("message", Text),
    Column("rows_in_sheet", Integer),  # data rows of the Expenses sheet, from Excel
    Column("expense_sheet", String),  # sheet name as written, e.g. "Dépenses"
    Column("header_row", Integer),  # Excel row of the expense header
    Column("column_map_json", Text),  # how each column was understood
    Column("same_as_file_id", ForeignKey("source_file.id")),  # for 'unchanged'
)

# Project metadata as written in one file version. Never updated: a replacement adds a
# new version, so the budget behind any past figure can always be found again.
project_version = Table(
    "project_version",
    metadata,
    Column("file_id", ForeignKey("source_file.id"), primary_key=True),
    Column("project_id", String, nullable=False, index=True),
    Column("project_name", String, nullable=False),
    Column("donor", String, nullable=False),
    Column("programme", String, nullable=False),
    Column("country", String, nullable=False),
    Column("sector", String, nullable=False),
    Column("start_date", Date, nullable=False),
    Column("end_date", Date, nullable=False),
    # Approved budget for the whole project duration.
    Column("approved_budget_cents", Integer, nullable=False),
    Column("currency", String(3), nullable=False),
    Column("budget_cell", String, nullable=False),  # e.g. "Project!B10"
)

# Approved budget lines of one file version (optional "Budget" sheet).
budget_line = Table(
    "budget_line",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("file_id", ForeignKey("project_version.file_id"), nullable=False, index=True),
    Column("line_code", String, nullable=False),
    Column("label", String, nullable=False),
    Column("amount_cents", Integer, nullable=False),
    Column("sheet_name", String, nullable=False),
    Column("row_number", Integer, nullable=False),
)

# One row per project: which file version is active.
project = Table(
    "project",
    metadata,
    Column("project_id", String, primary_key=True),
    Column("active_file_id", ForeignKey("project_version.file_id"), nullable=False),
)

expense_row = Table(
    "expense_row",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("file_id", ForeignKey("source_file.id"), nullable=False, index=True),
    Column("sheet_name", String, nullable=False),
    Column("row_number", Integer, nullable=False),
    Column("raw_json", Text, nullable=False),  # original cell values, untouched
    Column("decision", String, nullable=False),
    Column("reference", String),
    Column("expense_date", Date),
    Column("supplier", String),
    Column("category", String),
    Column("amount_cents", Integer),
    Column("currency", String(3)),
    Column("document_ref", String),
    Column("duplicate_of_row", Integer),
)

row_issue = Table(
    "row_issue",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("expense_row_id", ForeignKey("expense_row.id"), nullable=False, index=True),
    Column("rule_code", String, nullable=False),
    Column("severity", String, nullable=False),
    Column("message", Text, nullable=False),
    Column("observed", Text, nullable=False),
)

# Human review of a pending row. The latest review of a row decides whether it counts;
# earlier reviews stay as history. The imported decision itself is never changed.
row_review = Table(
    "row_review",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("expense_row_id", ForeignKey("expense_row.id"), nullable=False, index=True),
    Column("decision", String, nullable=False),  # accepted | rejected
    Column("reason", Text, nullable=False),
    Column("operator", String, nullable=False),
    Column("reviewed_at", String, nullable=False),
)

replacement = Table(
    "replacement",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("project_id", ForeignKey("project.project_id"), nullable=False),
    Column("previous_file_id", ForeignKey("source_file.id"), nullable=False),
    Column("new_file_id", ForeignKey("source_file.id"), nullable=False),
    Column("batch_id", ForeignKey("import_batch.id"), nullable=False),
    Column("reason", Text, nullable=False),
    Column("operator", String, nullable=False),
    Column("replaced_at", String, nullable=False),
)


def create_db_engine(db_path: Path) -> Engine:
    """Open (and create if needed) the local SQLite database. No network access."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    event.listen(engine, "connect", _enable_foreign_keys)
    metadata.create_all(engine)
    return engine


def _enable_foreign_keys(dbapi_connection, _record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()
