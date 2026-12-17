# AURUM indicator dictionary

> **Synthetic demo data.** These definitions describe the AURUM demonstrator; they are
> not the accounting policy of any real organisation.

The dictionary is defined once, in `src/aurum/indicators.py` (`INDICATORS`). The same
definitions feed the dashboard help, the `indicators.csv` export and this page;
`tests/test_docs.py` checks that every indicator of the code has a section here.

Every figure is computed once, in `src/aurum/money.py` and `src/aurum/finance.py`, and
every view (command line, API, dashboard, exports, assistant) reads it through
`src/aurum/service.py`. The full rules (money, row decisions, reviews, versions,
reconciliation) are in [FINANCE.md](FINANCE.md). How to rebuild these indicators in
Power BI from the CSV exports: [POWERBI.md](POWERBI.md).

General rules that apply to every indicator:

- Money is stored as **integer cents** and handled as `Decimal`; never as float.
- Amounts in different currencies are **never added**: every total is per currency.
- Only the **active version** of each project workbook counts.
- A **period filter** selects expenses by date; budgets always stay the approved budget
  for the **whole project duration**.

## Approved budget

| Field | Value |
|---|---|
| Name | Approved budget |
| Definition | Budget approved for the whole project duration, from the active workbook version. |
| Formula | `project_version.approved_budget_cents / 100` |
| Unit | currency of the project |
| Implemented in | `finance.load_project_financials` |
| Notes | Never pro-rated to a period filter. |

Read from the `Project` sheet of the active version and traced to its cell (for example
`Project!B10`). Each project has one row and one active version, so a budget is never
counted twice.

## Retained expenses

| Field | Value |
|---|---|
| Name | Retained expenses |
| Definition | Sum of the expense rows whose effective decision is accepted, in the active version. |
| Formula | `SUM(amount) WHERE effective decision = accepted AND currency = project currency [AND date in period]` |
| Unit | currency of the project |
| Implemented in | `finance.load_project_financials` |
| Notes | Effective decision = latest human review, otherwise the import decision. |

A row also counts only if its currency is the **project currency** (see the row
decisions table below). In the exports, `expenses.csv` carries this result per row in
`counted_in_totals`.

## Balance

| Field | Value |
|---|---|
| Name | Balance |
| Definition | What remains of the approved budget. |
| Formula | `Approved budget - Retained expenses` |
| Unit | currency of the project |
| Implemented in | `finance.ProjectFinancials.balance_cents` |
| Notes | Negative when the project is over budget. |

## Overrun

| Field | Value |
|---|---|
| Name | Overrun |
| Definition | Amount spent above the approved budget. |
| Formula | `MAX(0, Retained expenses - Approved budget)` |
| Unit | currency of the project |
| Implemented in | `finance.ProjectFinancials.overrun_cents` |
| Notes | Shown separately; also netted in the portfolio balance. |

A project with an overrun has the status `OVER BUDGET`. The portfolio overrun is the sum
of the project overruns.

## Utilization rate

| Field | Value |
|---|---|
| Name | Utilization rate |
| Definition | Share of the approved budget already retained. |
| Formula | `Retained expenses / Approved budget x 100, rounded half-up to 2 decimals` |
| Unit | % |
| Implemented in | `money.utilization_percent` |
| Notes | Not computable (n/a) when the budget is 0. |

Spending on a zero budget is an overrun. The rounding is for display only.

## Portfolio utilization rate

| Field | Value |
|---|---|
| Name | Portfolio utilization rate |
| Definition | Utilization of a group of projects. |
| Formula | `SUM(Retained expenses) / SUM(Approved budget) x 100, per currency` |
| Unit | % |
| Implemented in | `finance.summarize_portfolio` |
| Notes | Never an average of project percentages; never mixes currencies. |

Example (reference case, [FINANCE.md](FINANCE.md) section 8): 13,000 / 15,000 = 86.67%,
whereas the average of the project rates would give a different, wrong figure.

## Budget line utilization

| Field | Value |
|---|---|
| Name | Budget line utilization |
| Definition | Utilization of one approved budget line (Budget sheet). |
| Formula | `SUM(accepted expenses charged to the line) / line amount x 100` |
| Unit | % |
| Implemented in | `finance.load_budget_line_usage` |
| Notes | Expenses matched to lines by code, letter case ignored. |

Only for workbooks with a `Budget` sheet. Expenses accepted by review on no approved line
appear on a separate `(unallocated)` line, so the lines always add up to the project's
retained expenses.

## Rows not in totals

| Field | Value |
|---|---|
| Name | Rows not in totals |
| Definition | Rows of active versions excluded from retained expenses, by decision. |
| Formula | `COUNT(rows) GROUP BY effective decision WHERE decision <> accepted` |
| Unit | rows |
| Implemented in | `finance.count_excluded_rows` |
| Notes | pending, rejected, duplicate, empty. |

With a period filter, rows without a readable date cannot be placed in the period and are
left out of this count.

## Row decisions: what enters the totals

Every expense row receives exactly one decision at import. A human review can later
accept or reject a `pending` row; the latest review is the effective decision.

| Decision | Counted in retained expenses? | Meaning |
|---|---|---|
| `accepted` | **yes**, if the row is in the project currency | Valid row. It may carry informative alerts. |
| `pending` | no | Needs a human review before it can count. |
| `rejected` | no | Blocking error in the row. |
| `duplicate` | no | Exact copy of an earlier row of the same file. |
| `empty` | no | Row with no value at all. |

**A row counts only if its effective decision is `accepted` and its currency is the
project currency.** A row in another currency is never added to a total, even after a
review.

The rule codes behind each decision, their severity and the proposed actions are listed
in [FINANCE.md](FINANCE.md), section 4.
