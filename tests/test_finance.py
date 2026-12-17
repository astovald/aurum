"""Pure financial rules, without database: the reference case of milestone 1."""

from decimal import Decimal

from aurum.finance import BudgetStatus, ProjectFinancials, summarize_portfolio


def make(project_id: str, budget: int, retained: int, currency: str = "EUR"):
    return ProjectFinancials(
        project_id=project_id,
        project_name=project_id,
        donor="d",
        programme="p",
        country="c",
        sector="s",
        currency=currency,
        budget_cents=budget * 100,
        retained_cents=retained * 100,
        active_file_id=1,
    )


def test_project_a_balance_and_utilization():
    a = make("A", 10_000, 7_500)
    assert a.balance_cents == 250_000
    assert a.utilization == Decimal("75.00")
    assert a.status is BudgetStatus.WITHIN_BUDGET


def test_project_b_overrun_stays_visible():
    b = make("B", 5_000, 5_500)
    assert b.balance_cents == -50_000
    assert b.overrun_cents == 50_000
    assert b.utilization == Decimal("110.00")
    assert b.status is BudgetStatus.OVER_BUDGET


def test_project_c_zero_budget_has_no_rate():
    c = make("C", 0, 0)
    assert c.utilization is None
    assert c.status is BudgetStatus.NO_BUDGET


def test_spending_without_budget_is_an_overrun():
    d = make("D", 0, 100)
    assert d.utilization is None
    assert d.overrun_cents == 10_000
    assert d.status is BudgetStatus.OVER_BUDGET


def test_portfolio_uses_totals_not_average_of_percentages():
    projects = [make("A", 10_000, 7_500), make("B", 5_000, 5_500), make("C", 0, 0)]
    [eur] = summarize_portfolio(projects)
    assert eur.budget_cents == 1_500_000
    assert eur.retained_cents == 1_300_000
    assert eur.balance_cents == 200_000
    assert eur.utilization == Decimal("86.67")  # an average of 75% and 110% would be 92.50%
    assert eur.overrun_cents == 50_000


def test_portfolio_never_adds_different_currencies():
    totals = summarize_portfolio([make("A", 100, 50, "EUR"), make("X", 200, 20, "USD")])
    assert [(t.currency, t.budget_cents) for t in totals] == [("EUR", 10_000), ("USD", 20_000)]
