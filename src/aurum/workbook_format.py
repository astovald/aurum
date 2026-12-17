"""The expected layout of a project workbook, shared by the generator and the reader.

One workbook = one project.
- Sheet "Project": two columns (field, value), one field per row.
- Sheet "Expenses": optional title rows, a header row, then one expense per row.
- Sheet "Budget" (optional): one approved budget line per row (code, label, amount).

Real workbooks are not uniform, so sheet names, field names and column headers are
matched through explicit alias lists (English and French). A header is normalised first:
'Montant (EUR)' -> 'montant_eur', 'Pièce n°' -> 'piece_n'. Only names listed here are
recognised: AURUM never guesses a column from its content.
"""

import re
import unicodedata

PROJECT_SHEET = "Project"
EXPENSES_SHEET = "Expenses"
BUDGET_SHEET = "Budget"

SHEET_ALIASES = {
    PROJECT_SHEET: ("project", "projet", "project_info", "fiche_projet"),
    EXPENSES_SHEET: ("expenses", "depenses", "expenditure", "expenditures", "ledger"),
    BUDGET_SHEET: ("budget", "budget_lines", "lignes_budgetaires"),
}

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

PROJECT_FIELD_ALIASES = {
    "project_id": ("project_id", "project_code", "code_projet", "id_projet"),
    "project_name": ("project_name", "title", "nom_du_projet", "intitule"),
    "donor": ("donor", "funder", "bailleur"),
    "programme": ("programme", "program", "programme_name"),
    "country": ("country", "pays"),
    "sector": ("sector", "secteur"),
    "start_date": ("start_date", "date_de_debut", "debut"),
    "end_date": ("end_date", "date_de_fin", "fin"),
    "approved_budget": ("approved_budget", "budget", "budget_approuve", "total_budget"),
    "currency": ("currency", "devise"),
}

EXPENSE_COLUMNS = (
    "reference",
    "date",
    "supplier",
    "category",
    "amount",
    "currency",
    "document_ref",
)

EXPENSE_COLUMN_ALIASES = {
    "reference": (
        "reference",
        "ref",
        "expense_ref",
        "expense_id",
        "voucher",
        "piece_n",
        "piece_no",
        "numero_de_piece",
        "n_piece",
        "no_piece",
    ),
    "date": ("date", "expense_date", "invoice_date", "date_facture", "date_de_la_depense"),
    "supplier": ("supplier", "vendor", "payee", "fournisseur", "beneficiaire"),
    "category": ("category", "budget_line", "budget_line_code", "categorie", "ligne_budgetaire"),
    "amount": ("amount", "amount_eur", "value", "montant", "montant_eur"),
    "currency": ("currency", "ccy", "cur", "devise"),
    "document_ref": (
        "document_ref",
        "document",
        "supporting_document",
        "receipt",
        "justificatif",
        "ref_justificatif",
    ),
}

BUDGET_COLUMNS = ("line_code", "label", "amount")

BUDGET_COLUMN_ALIASES = {
    "line_code": ("line_code", "code", "budget_line", "code_ligne"),
    "label": ("label", "description", "libelle"),
    "amount": ("amount", "budget", "montant"),
}

HEADER_SEARCH_ROWS = 10  # the header row may follow a few title rows


def normalize_header(value: object) -> str:
    """'  Montant (EUR) ' -> 'montant_eur'; 'Pièce n°' -> 'piece_n'."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")


def canonical_name(header: str, aliases: dict[str, tuple[str, ...]]) -> str | None:
    """Canonical name for a normalised header, or None when it is not recognised."""
    for canonical, names in aliases.items():
        if header in names:
            return canonical
    return None


def matching_sheet_names(sheet_names: list[str], canonical: str) -> list[str]:
    """The workbook's own names for a canonical sheet ('Dépenses' for 'Expenses')."""
    accepted = SHEET_ALIASES[canonical]
    return [name for name in sheet_names if normalize_header(name) in accepted]
