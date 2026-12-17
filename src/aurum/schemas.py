"""Pydantic models of what AURUM shows. Shared by the API, the dashboard, the exports and
the assistant, so that every view carries the same fields with the same meaning.

Amounts are given twice: as exact integer cents (for machines) and as Decimal with two
decimals (for people). Neither is ever a float.
"""

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class Model(BaseModel):
    model_config = ConfigDict(frozen=True)


class ScopeInfo(Model):
    filters: dict[str, str | None]
    description: str
    budget_note: str


class Totals(Model):
    currency: str
    project_count: int
    budget: Decimal
    retained: Decimal
    balance: Decimal
    overrun: Decimal
    utilization_pct: Decimal | None
    budget_cents: int
    retained_cents: int


class ProjectSummary(Model):
    project_id: str
    project_name: str
    donor: str
    programme: str
    country: str
    sector: str
    currency: str
    budget: Decimal
    retained: Decimal
    balance: Decimal
    overrun: Decimal
    utilization_pct: Decimal | None
    status: str
    budget_cents: int
    retained_cents: int


class PortfolioSummary(Model):
    scope: ScopeInfo
    totals: list[Totals]
    projects: list[ProjectSummary]
    rows_not_in_totals: dict[str, int]
    data_version: str


class BudgetLine(Model):
    line_code: str
    label: str
    budget: Decimal
    retained: Decimal
    balance: Decimal
    utilization_pct: Decimal | None
    source: str


class ProjectDetail(Model):
    scope: ScopeInfo
    project: ProjectSummary
    start_date: date
    end_date: date
    active_file_id: int
    active_file_name: str
    active_file_sha256: str | None
    budget_cell: str
    budget_lines: list[BudgetLine]
    issue_count: int


class Expense(Model):
    row_id: int
    project_id: str
    reference: str | None
    expense_date: date | None
    supplier: str | None
    category: str | None
    amount: Decimal | None
    amount_cents: int | None
    currency: str | None
    document_ref: str | None
    import_decision: str
    decision: str
    counted_in_totals: bool
    file_id: int
    file_name: str
    sheet_name: str
    row_number: int
    excel_location: str


class ExceptionItem(Model):
    row_id: int
    project_id: str
    excel_location: str
    reference: str | None
    rule_code: str
    severity: str
    message: str
    observed: str
    import_decision: str
    decision: str
    reviewed: bool
    effect_on_totals: str
    proposed_action: str


class Overrun(Model):
    project_id: str
    currency: str
    budget: Decimal
    retained: Decimal
    overrun: Decimal


class LineOverrun(Model):
    project_id: str
    line_code: str
    budget: Decimal
    retained: Decimal
    overrun: Decimal
    source: str


class SharedDocument(Model):
    supplier: str
    document_ref: str
    amount: Decimal
    currency: str
    occurrences: list[str]  # "PROJECT row #ID (Excel row N)", two or more


class ExceptionReport(Model):
    scope: ScopeInfo
    row_issues: list[ExceptionItem]
    overruns: list[Overrun]
    shared_documents: list[SharedDocument]
    line_overruns: list[LineOverrun] = []


class ImportedFile(Model):
    batch_id: int
    started_at: str
    file_id: int
    file_name: str
    project_id: str | None
    outcome: str
    outcome_code: str | None
    message: str | None
    sha256: str | None


class TraceCell(Model):
    column: str
    header: str
    field: str | None
    value: str | int | float | bool | None
    formula: str | None = None


class Trace(Model):
    row_id: int
    project_id: str
    reference: str | None
    import_decision: str
    decision: str
    counted_in_totals: bool
    amount: Decimal | None
    currency: str | None
    excel_location: str
    file_path: str
    sha256: str | None
    batch_id: int
    imported_at: str
    cells: list[TraceCell]
    issues: list[dict[str, str]]
    reviews: list[dict[str, str]]


class FilterOptions(Model):
    programmes: list[str]
    donors: list[str]
    countries: list[str]
    sectors: list[str]
    projects: list[str]
    first_expense_date: date | None
    last_expense_date: date | None
