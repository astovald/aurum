"""The expected layout of a project workbook, shared by the generator and the reader.

One workbook = one project.
- Sheet "Project": two columns (field, value), one field per row.
- Sheet "Expenses": a header row, then one expense per row.
"""

PROJECT_SHEET = "Project"
EXPENSES_SHEET = "Expenses"

PROJECT_FIELDS = (
    "project_id",
    "project_name",
    "donor",
    "programme",
    "country",
    "sector",
    "start_date",
    "end_date",
    "approved_budget",
    "currency",
)

EXPENSE_COLUMNS = (
    "reference",
    "date",
    "supplier",
    "category",
    "amount",
    "currency",
    "document_ref",
)


def normalize_header(value: object) -> str:
    """'Document Ref ' -> 'document_ref'. Column aliases come in milestone 2."""
    return str(value or "").strip().lower().replace(" ", "_")
