"""Dictionary of the indicators AURUM shows. One definition, reused by the dashboard help,
the CSV export (indicators.csv) and docs/INDICATORS.md (checked by a test)."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Indicator:
    name: str
    definition: str
    formula: str
    unit: str
    implemented_in: str
    notes: str = ""


INDICATORS = (
    Indicator(
        "Approved budget",
        "Budget approved for the whole project duration, from the active workbook version.",
        "project_version.approved_budget_cents / 100",
        "currency of the project",
        "finance.load_project_financials",
        "Never pro-rated to a period filter.",
    ),
    Indicator(
        "Retained expenses",
        "Sum of the expense rows whose effective decision is accepted, in the active version.",
        "SUM(amount) WHERE effective decision = accepted AND currency = project currency "
        "[AND date in period]",
        "currency of the project",
        "finance.load_project_financials",
        "Effective decision = latest human review, otherwise the import decision.",
    ),
    Indicator(
        "Balance",
        "What remains of the approved budget.",
        "Approved budget - Retained expenses",
        "currency of the project",
        "finance.ProjectFinancials.balance_cents",
        "Negative when the project is over budget.",
    ),
    Indicator(
        "Overrun",
        "Amount spent above the approved budget.",
        "MAX(0, Retained expenses - Approved budget)",
        "currency of the project",
        "finance.ProjectFinancials.overrun_cents",
        "Shown separately; also netted in the portfolio balance.",
    ),
    Indicator(
        "Utilization rate",
        "Share of the approved budget already retained.",
        "Retained expenses / Approved budget x 100, rounded half-up to 2 decimals",
        "%",
        "money.utilization_percent",
        "Not computable (n/a) when the budget is 0.",
    ),
    Indicator(
        "Portfolio utilization rate",
        "Utilization of a group of projects.",
        "SUM(Retained expenses) / SUM(Approved budget) x 100, per currency",
        "%",
        "finance.summarize_portfolio",
        "Never an average of project percentages; never mixes currencies.",
    ),
    Indicator(
        "Budget line utilization",
        "Utilization of one approved budget line (Budget sheet).",
        "SUM(accepted expenses charged to the line) / line amount x 100",
        "%",
        "finance.load_budget_line_usage",
        "Expenses matched to lines by code, letter case ignored.",
    ),
    Indicator(
        "Rows not in totals",
        "Rows of active versions excluded from retained expenses, by decision.",
        "COUNT(rows) GROUP BY effective decision WHERE decision <> accepted",
        "rows",
        "finance.count_excluded_rows",
        "pending, rejected, duplicate, empty.",
    ),
)
