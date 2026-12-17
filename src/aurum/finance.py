"""Financial indicators. The single implementation shared by every view (CLI now, API later).

Definitions (see docs/FINANCE.md):
- retained expenses = sum of ACCEPTED rows of the project's active file version
- balance           = approved budget - retained expenses (negative when over budget)
- utilization       = retained / budget, in %; not computable when the budget is 0
- portfolio figures are computed on totals per currency, never by averaging
  project percentages, and never by adding different currencies together.
"""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import Connection, func, select

from aurum import db
from aurum.money import utilization_percent
from aurum.rules import Decision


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


def load_project_financials(conn: Connection) -> list[ProjectFinancials]:
    """One row per project (table `project`), joined to the metadata of its active
    version (exactly one `project_version` row). Expenses are aggregated per file
    *before* the join, so a budget can never be counted twice."""
    retained = (
        select(
            db.expense_row.c.file_id,
            func.sum(db.expense_row.c.amount_cents).label("retained_cents"),
        )
        .where(db.expense_row.c.decision == Decision.ACCEPTED.value)
        .group_by(db.expense_row.c.file_id)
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


def count_excluded_rows(conn: Connection) -> dict[str, int]:
    """Rows of active files that are NOT in the totals, by decision."""
    query = (
        select(db.expense_row.c.decision, func.count())
        .join(db.project, db.project.c.active_file_id == db.expense_row.c.file_id)
        .where(db.expense_row.c.decision != Decision.ACCEPTED.value)
        .group_by(db.expense_row.c.decision)
    )
    return {decision: count for decision, count in conn.execute(query)}
