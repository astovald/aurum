"""Financial indicators. The single implementation shared by every view (CLI now, API later).

Definitions (see docs/FINANCE.md):
- retained expenses = sum of the rows whose *effective* decision is ACCEPTED, in the
                      project's active file version. The effective decision is the
                      latest human review of the row if there is one, otherwise the
                      decision taken at import.
- balance           = approved budget - retained expenses (negative when over budget)
- utilization       = retained / budget, in %; not computable when the budget is 0
- portfolio figures are computed on totals per currency, never by averaging
  project percentages, and never by adding different currencies together.
"""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import Connection, and_, case, func, or_, select

from aurum import db
from aurum.money import utilization_percent
from aurum.rules import Decision, comparison_key
from aurum.scope import ALL, Scope


class BudgetStatus(StrEnum):
    WITHIN_BUDGET = "within budget"
    OVER_BUDGET = "OVER BUDGET"
    NO_BUDGET = "no budget"


@dataclass(frozen=True)
class ProjectFinancials:
    project_id: str
    project_name: str
    donor: str
    programme: str
    country: str
    sector: str
    currency: str
    budget_cents: int
    retained_cents: int
    active_file_id: int

    @property
    def balance_cents(self) -> int:
        return self.budget_cents - self.retained_cents

    @property
    def overrun_cents(self) -> int:
        return max(0, -self.balance_cents)

    @property
    def utilization(self) -> Decimal | None:
        return utilization_percent(self.retained_cents, self.budget_cents)

    @property
    def status(self) -> BudgetStatus:
        if self.overrun_cents > 0:
            return BudgetStatus.OVER_BUDGET
        if self.budget_cents == 0:
            return BudgetStatus.NO_BUDGET
        return BudgetStatus.WITHIN_BUDGET


@dataclass(frozen=True)
class PortfolioTotals:
    currency: str
    project_count: int
    budget_cents: int
    retained_cents: int
    overrun_cents: int  # sum of project overruns, shown separately (not netted)

    @property
    def balance_cents(self) -> int:
        return self.budget_cents - self.retained_cents

    @property
    def utilization(self) -> Decimal | None:
        return utilization_percent(self.retained_cents, self.budget_cents)


def summarize_portfolio(projects: list[ProjectFinancials]) -> list[PortfolioTotals]:
    """One total per currency. Each project budget is counted exactly once."""
    by_currency: dict[str, list[ProjectFinancials]] = defaultdict(list)
    for item in projects:
        by_currency[item.currency].append(item)
    return [
        PortfolioTotals(
            currency=currency,
            project_count=len(items),
            budget_cents=sum(p.budget_cents for p in items),
            retained_cents=sum(p.retained_cents for p in items),
            overrun_cents=sum(p.overrun_cents for p in items),
        )
        for currency, items in sorted(by_currency.items())
    ]


def effective_rows():
    """Every expense row with its effective decision (subquery).

    Columns: id, file_id, amount_cents, category, expense_date, currency,
    project_currency, import_decision, decision (effective), reviewed (1 when a human
    review decided), counted (1 when the row enters the totals).

    A row is counted only if its effective decision is accepted AND its currency is the
    project currency: even a mistaken review can never add another currency to a total.
    """
    review = db.row_review.c
    latest = (
        select(review.expense_row_id, func.max(review.id).label("review_id"))
        .group_by(review.expense_row_id)
        .subquery()
    )
    reviewed = (
        select(review.expense_row_id, review.decision)
        .join(latest, latest.c.review_id == review.id)
        .subquery()
    )
    r, v = db.expense_row.c, db.project_version.c
    effective = func.coalesce(reviewed.c.decision, r.decision)
    return (
        select(
            r.id,
            r.file_id,
            r.amount_cents,
            r.category,
            r.expense_date,
            r.currency,
            v.currency.label("project_currency"),
            r.decision.label("import_decision"),
            effective.label("decision"),
            case((reviewed.c.decision.is_not(None), 1), else_=0).label("reviewed"),
            case(
                (and_(effective == Decision.ACCEPTED.value, r.currency == v.currency), 1),
                else_=0,
            ).label("counted"),
        )
        .select_from(db.expense_row)
        .outerjoin(reviewed, reviewed.c.expense_row_id == r.id)
        .outerjoin(db.project_version, v.file_id == r.file_id)
        .subquery()
    )


def period_conditions(rows, scope: Scope) -> list:
    """SQL conditions keeping the expense rows dated inside the scope's period."""
    conditions = []
    if scope.period_start is not None:
        conditions.append(rows.c.expense_date >= scope.period_start)
    if scope.period_end is not None:
        conditions.append(rows.c.expense_date <= scope.period_end)
    return conditions


def listing_period_conditions(rows, scope: Scope) -> list:
    """For lists of rows (not totals): rows dated in the period, plus rows WITHOUT a
    readable date, which cannot be placed in any period and always need attention.

    Totals use period_conditions only: a counted row always has a valid date.
    """
    if not scope.has_period:
        return []
    return [or_(and_(*period_conditions(rows, scope)), rows.c.expense_date.is_(None))]


def project_conditions(scope: Scope) -> list:
    """SQL conditions on the active project version (programme, donor, country...)."""
    v = db.project_version.c
    pairs = [
        (v.programme, scope.programme),
        (v.donor, scope.donor),
        (v.country, scope.country),
        (v.sector, scope.sector),
        (v.project_id, scope.project_id),
    ]
    return [column == value.strip() for column, value in pairs if value is not None]


def load_project_financials(conn: Connection, scope: Scope = ALL) -> list[ProjectFinancials]:
    """One row per project (table `project`), joined to the metadata of its active
    version (exactly one `project_version` row). Expenses are aggregated per file
    *before* the join, so a budget can never be counted twice.

    With a period, only expenses dated in the period are retained; the budget stays the
    approved budget for the whole project duration (see scope.Scope.budget_note).
    """
    rows = effective_rows()
    retained = (
        select(rows.c.file_id, func.sum(rows.c.amount_cents).label("retained_cents"))
        .where(rows.c.counted == 1, *period_conditions(rows, scope))
        .group_by(rows.c.file_id)
        .subquery()
    )
    v = db.project_version.c
    query = (
        select(
            v.project_id,
            v.project_name,
            v.donor,
            v.programme,
            v.country,
            v.sector,
            v.currency,
            v.approved_budget_cents,
            db.project.c.active_file_id,
            func.coalesce(retained.c.retained_cents, 0).label("retained_cents"),
        )
        .select_from(db.project)
        .join(db.project_version, v.file_id == db.project.c.active_file_id)
        .outerjoin(retained, retained.c.file_id == db.project.c.active_file_id)
        .where(*project_conditions(scope))
        .order_by(v.project_id)
    )
    return [
        ProjectFinancials(
            project_id=row.project_id,
            project_name=row.project_name,
            donor=row.donor,
            programme=row.programme,
            country=row.country,
            sector=row.sector,
            currency=row.currency,
            budget_cents=row.approved_budget_cents,
            retained_cents=int(row.retained_cents),
            active_file_id=row.active_file_id,
        )
        for row in conn.execute(query)
    ]


def count_excluded_rows(conn: Connection, scope: Scope = ALL) -> dict[str, int]:
    """Rows of active files in the scope that are NOT in the totals, by effective decision.

    With a period: rows dated in it, plus rows without a readable date (same rule as the
    exception list and the expense list, see listing_period_conditions).
    """
    rows = effective_rows()
    query = (
        select(rows.c.decision, func.count())
        .join(db.project, db.project.c.active_file_id == rows.c.file_id)
        .join(db.project_version, db.project_version.c.file_id == rows.c.file_id)
        .where(
            rows.c.counted == 0,
            *listing_period_conditions(rows, scope),
            *project_conditions(scope),
        )
        .group_by(rows.c.decision)
    )
    return {decision: count for decision, count in conn.execute(query)}


UNALLOCATED = "(unallocated)"


@dataclass(frozen=True)
class BudgetLineUsage:
    line_code: str
    label: str
    budget_cents: int
    retained_cents: int
    budget_cell: str  # e.g. "Budget!C3"

    @property
    def balance_cents(self) -> int:
        return self.budget_cents - self.retained_cents

    @property
    def utilization(self) -> Decimal | None:
        return utilization_percent(self.retained_cents, self.budget_cents)


def load_budget_line_usage(
    conn: Connection, project_id: str, scope: Scope = ALL
) -> list[BudgetLineUsage]:
    """Budget lines of the active version with the accepted expenses charged to each.

    Expenses are matched to a line by comparison key (case and spacing ignored), the same
    key the import rules use. Empty when the project has no Budget sheet.
    """
    active = conn.execute(
        select(db.project.c.active_file_id).where(db.project.c.project_id == project_id)
    ).scalar()
    if active is None:
        return []
    rows = effective_rows()
    spent: dict[str, int] = defaultdict(int)
    for category, amount in conn.execute(
        select(rows.c.category, rows.c.amount_cents).where(
            rows.c.file_id == active,
            rows.c.counted == 1,
            *period_conditions(rows, scope),
        )
    ):
        spent[comparison_key(category or "")] += amount
    lines = list(
        conn.execute(
            select(db.budget_line)
            .where(db.budget_line.c.file_id == active)
            .order_by(db.budget_line.c.row_number)
        )
    )
    usage = [
        BudgetLineUsage(
            line_code=line.line_code,
            label=line.label,
            budget_cents=line.amount_cents,
            retained_cents=spent.pop(comparison_key(line.line_code), 0),
            budget_cell=f"{line.sheet_name}!row {line.row_number}",
        )
        for line in lines
    ]
    unallocated = sum(spent.values())
    if lines and unallocated:
        # Accepted after review although not on an approved line: shown, never hidden,
        # so that the lines always add up to the project's retained expenses.
        usage.append(
            BudgetLineUsage(UNALLOCATED, "Not on an approved budget line", 0, unallocated, "-")
        )
    return usage
