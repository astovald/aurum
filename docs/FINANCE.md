# AURUM financial rules

> Synthetic demo data. These rules describe the AURUM demonstrator; they are not the
> accounting policy of any real organisation.

This document is the reference for every figure AURUM shows. The rules are implemented
once, in `src/aurum/money.py`, `src/aurum/rules.py` and `src/aurum/finance.py`, and every
view (command line today; API, dashboard and exports later) reuses that single
implementation.

## 1. Scope of milestone 1

- Instrument: **grants only**, in **EUR only**. Commitments, guarantees, loans and
  disbursements are different instruments and will never be mixed with grant expenses.
- One workbook = one project. A project has one approved budget for its **whole
  duration** (no annual split yet).

## 2. Money representation

| Rule | Implementation |
|---|---|
| Amounts are stored as **integer cents** (`INTEGER` in SQLite). | `money.parse_amount_cents` |
| No float arithmetic on money. Excel numbers arrive as binary floats; they are converted through `Decimal(repr(value))`, never through float operations. | `money.to_decimal` |
| An input amount may have **at most 2 decimals**. Text and exact numbers must respect this exactly (`"12.345"` is rejected). Only Excel numbers, which arrive as binary floats, may carry storage noise: a residue below max(0.000001, 1e-14 x amount) is removed (`0.30000000000000004` -> `0.30`). Anything else is **rejected**, never rounded silently. | `money.parse_amount_cents` |
| Text amounts must be plain numbers with ASCII digits and a dot as decimal separator (`1234.56`). `1,234.56`, `12,50`, `N/A`, `1e3` are rejected (column and format variants come in milestone 2). | `money.to_decimal` |
| An amount above **100,000,000,000.00** is rejected. With at most 100,000 rows per file, every sum stays far below the 64-bit limit of SQLite integers. | `money.MAX_ABS_AMOUNT_CENTS`, `excel_reader.MAX_EXPENSE_ROWS` |
| Percentages are computed with `Decimal` and rounded **half-up to 2 decimals**, for display only. | `money.utilization_percent` |
| Different currencies are **never added together**. Totals are produced per currency. | `finance.summarize_portfolio` |

## 3. Indicators

| Indicator | Definition |
|---|---|
| Approved budget | Value of `approved_budget` in the `Project` sheet of the **active** workbook version (`project_version` table). Whole project duration. Traced to its cell (e.g. `Project!B10`). Earlier versions keep their own budget. |
| Retained expenses | Sum of the expense rows of the project's **active** workbook version whose **effective decision** is `accepted` **and whose currency is the project currency**. The effective decision is the latest human review of the row if there is one (section 5), otherwise the decision taken at import. |
| Budget line usage | With a `Budget` sheet: for each approved line, the accepted expenses charged to it (matched by line code, letter case ignored), its balance and utilization. Expenses accepted by review on no approved line appear on a separate "(unallocated)" line, so the lines always add up to the project's retained expenses. Shown by `aurum project`. |
| Balance | Approved budget - retained expenses. Negative when the project is over budget. |
| Overrun | `max(0, -balance)`. Always displayed explicitly ("OVER BUDGET by 500.00 EUR"). |
| Utilization rate | Retained / approved budget x 100, rounded half-up to 2 decimals. |
| Budget = 0 | Utilization is **not computable** (`n/a`). Spending on a zero budget is an overrun. |
| Portfolio utilization | Computed on the **totals** (sum of retained / sum of budgets) per currency, **never** as an average of project percentages. |
| Portfolio balance | Sum of budgets - sum of retained. Overruns are netted in it, so the sum of overruns is shown on a separate line. |

**No double counting of budgets.** The `project` table has exactly one row per project,
pointing to exactly one active `project_version`. Expenses are aggregated per file
*before* being joined to projects, so a project with N expense rows can never have its
budget counted N times. Project identifiers are normalised (`agr-sn-001` = `AGR-SN-001`),
so a change of letter case can never create a second project.

## 4. Row decisions: what enters the totals

Every row of the `Expenses` sheet receives exactly **one** decision at import. Only
`accepted` rows are counted, unless a human review later decides otherwise for a
`pending` row (section 5).

| Decision | Counted? | Meaning |
|---|---|---|
| `accepted` | **yes** | Valid row. It may carry informative alerts. |
| `pending` | no | Needs a human review before it can count. |
| `rejected` | no | Blocking error in the row. |
| `duplicate` | no | Exact copy of an earlier row of the same file. |
| `empty` | no | Row with no value at all. |

Each issue found on a row has a severity: **blocking** (the row is rejected), **pending**
(the row waits for review) or **info** (alert only, the row can still be accepted).

| Rule code | Severity | Observed situation |
|---|---|---|
| `REFERENCE_MISSING` | blocking | No expense reference. |
| `DATE_INVALID` | blocking | Missing or unreadable date. |
| `AMOUNT_INVALID` | blocking | Amount is not a plain number, has more than 2 decimals, exceeds the limit, or is a formula that Excel never calculated. |
| `AMOUNT_ZERO` | blocking | Amount is zero. |
| `CURRENCY_MISSING` | blocking | No currency. |
| `TOTAL_ROW` | blocking | A "Total" / "Sous-total" row inside the expense table: recognised, never counted as an expense. |
| `AMOUNT_NEGATIVE` | pending | Negative amount (credit note?) - needs review. |
| `CURRENCY_MISMATCH` | pending | Currency different from the project currency (only EUR projects exist for now): isolated, never added to totals. |
| `DATE_OUT_OF_PERIOD` | pending | Date outside the project start/end dates. |
| `DOCUMENT_MISSING` | pending | No supporting document reference, or a placeholder instead of one (`N/A`, `-`, `TBC`, `néant`...): not eligible until justified. |
| `SUPPLIER_MISSING` | pending | No supplier. |
| `REFERENCE_REUSED` | pending | Same reference (letter case ignored) used on another row with different values: **both** rows wait for review, because nothing tells which one is right. |
| `DUPLICATE_EXACT` | info | Exact copy of an earlier row (same reference, date, supplier, category, amount, currency, document; letter case and spacing ignored): the copy is set to `duplicate`, the first occurrence keeps its own decision. |
| `REFERENCE_ON_REJECTED_ROW` | info | Valid row whose reference also appears on a rejected row (a correction, or a second expense?). |
| `UNKNOWN_BUDGET_LINE` | pending | The workbook has a `Budget` sheet and the expense category is empty or is not one of its line codes. |
| `CATEGORY_MISSING` | info | No category, in a workbook without `Budget` sheet. The row can still be accepted. |
| `ROW_HIDDEN` | info | Row hidden in Excel. It is imported like any other row, never ignored. |

A flagged row is **a point to check, never evidence of fraud**.

Every cell of the row is kept in the provenance, including values in columns without a
header and the text of formulas. `aurum exceptions` lists every issue with its effect on
the totals and a proposed action (`rules.RULE_GUIDANCE`).

### Budget lines

A workbook may contain a `Budget` sheet (or `Lignes budgétaires`, `Budget lines`) with
one approved line per row: code, label, amount. When it exists:

- the line amounts must add up **exactly** to the approved budget, otherwise the file is
  rejected (`BUDGET_LINES_MISMATCH`): nobody could tell which figure is right;
- line codes must be present and unique (`INVALID_BUDGET_LINE`);
- every expense must be charged to one of these codes (`UNKNOWN_BUDGET_LINE` otherwise).

Each version keeps its own lines (`budget_line` table), traced to their row.

### Project-level and cross-project exceptions

Computed when asked, never stored, so they always reflect the current data:

- **budget overrun**: retained expenses above the approved budget;
- **same document counted on several rows**: same supplier, document reference and amount
  counted in two projects, or twice in one project under different references. It may be
  a legitimate split; it must be documented;
- **budget line over its approved amount**.

A `Budget` sheet may end with a "Total" row: it is not a line, but its amount must equal
the sum of the lines (otherwise `BUDGET_LINES_MISMATCH`). Sheets AURUM does not read are
named in the import message, so a misnamed Budget sheet cannot go unnoticed.

## 5. Human review of pending rows

`aurum review ROW_ID --accept|--reject --reason "..."` records a decision on a `pending`
row of an active file version.

- Only `pending` rows can be reviewed. `rejected` and `duplicate` rows hold wrong or
  repeated data: the fix belongs in the source file, followed by a re-import.
- A row in another currency than the project's can be rejected but never accepted:
  currencies are never added. Even a review written outside AURUM would not make it count,
  because totals only take rows in the project currency.
- The reason is mandatory (at least 3 visible characters; invisible and control
  characters are removed); the operator (`AURUM_OPERATOR`) and the time are recorded.
- Reviews are appended to `row_review`. The imported decision is never modified. The
  latest review wins; earlier ones stay visible in `aurum trace --row ID`.
- Reviews belong to one file version. After a replacement, the rows of the new version
  start again from their own import decision (known limit).

Not yet implemented: cross-file duplicates with different amounts (split invoices are
only listed when the amounts are equal), FX conversion, rules configurable per donor.

## 6. Files, versions and re-imports

Every file processed gets one recorded outcome in `source_file`, with its SHA-256 hash:

| Outcome | When | Effect on totals |
|---|---|---|
| `imported` | First file seen for this project. | Its accepted rows count. |
| `unchanged` | Byte-identical (same SHA-256) to the active version. | None. No row is added. |
| `conflict` | Different content for a project that already has an active version (`DIFFERENT_VERSION`), or several different versions of one project in the same batch (`SEVERAL_VERSIONS_IN_BATCH`, even with `--replace`). | **None.** The previous version stays active. |
| `replacement` | Same as conflict, but the user ran `--replace --reason "..."`. | The new version becomes active; the old rows stay stored but stop counting. |
| `rejected` | The file cannot be imported, with a reason code: not `.xlsx`, Excel lock file, macro content, too large, unreadable, missing sheet or column, invalid project metadata or identifier, unsupported project currency, or an unexpected error (`INTERNAL_ERROR`). | None. No row is stored. |

- **Re-importing the same file changes no total** (outcome `unchanged`).
- **A modified version is never added on top of the previous one.** It is a `conflict`
  until someone replaces it deliberately, with a mandatory reason. Each replacement is
  logged in the `replacement` table (project, previous file, new file, batch, reason,
  operator, timestamp).
- Going back to an earlier version is a replacement like any other; the log marks it as
  a rollback.
- History is **append-only**: nothing is deleted or updated, except the
  `project.active_file_id` pointer, and each change of that pointer is logged. Each file
  version keeps its own project metadata and budget (`project_version`).
- **One bad file never stops a batch.** Each file is stored in its own transaction; if
  anything unexpected happens, the file is recorded as `rejected` and the next file goes
  on. Sub-folders are listed as skipped, never silently ignored.
- **Source workbooks are never modified.** They are read once into memory; the hash is
  computed on the exact bytes that are parsed. Macros are never executed (and
  macro-enabled files are refused).

## 7. Reconciliation

For each file that stores rows, `aurum reconcile` checks that the import decisions
balance:

```
rows in the Excel sheet = rows stored = accepted + pending + rejected + duplicate + empty
```

The first figure is counted by the Excel reader at import time and saved with the file;
the others are counted in the database afterwards. A lost or extra row therefore shows
as `MISMATCH`.

The accepted amount shown is the amount after human review, i.e. what the totals use.

A second check compares, for each project, the retained expenses of the report
(`finance.py`, SQL) with an **independent recomputation** in plain Python from the raw
tables (expense rows, reviews, active versions): latest review wins, accepted rows in the
project currency count. No `finance.py` query is reused, so a mistake in the report query
cannot hide itself. It also reports accepted rows in another currency. `aurum reconcile`
exits with code 1 if any check fails.

## 8. Reference case (milestone 1)

| Project | Budget | Rows in the workbook | Retained | Balance | Utilization |
|---|---:|---|---:|---:|---:|
| A `AGR-SN-001` | 10,000.00 | 4,000.00 + 3,500.00 + exact duplicate of the 4,000.00 row | 7,500.00 | 2,500.00 | 75.00% |
| B `AGR-KE-002` | 5,000.00 | 3,000.00 + 2,500.00 + one row with amount `N/A` | 5,500.00 | -500.00 (overrun 500.00) | 110.00% |
| C `ENE-PE-003` | 0.00 | none | 0.00 | 0.00 | n/a |
| **Portfolio EUR** | **15,000.00** | | **13,000.00** | **2,000.00** | **86.67%** |

86.67% = 13,000 / 15,000, rounded half-up. An average of the project rates would give a
different (and wrong) figure. These numbers are asserted by `tests/test_import_reference.py`
and `tests/test_cli.py`.

## 9. Workbook layouts (milestone 2)

Teams do not all write the same workbook. AURUM recognises, from explicit lists in
`src/aurum/workbook_format.py` (never by guessing from the content):

- sheet names: `Project`/`Projet`/`Project info`, `Expenses`/`Dépenses`/`Expenditure`/
  `Ledger`, `Budget`/`Lignes budgétaires`/`Budget lines`;
- field and column names in English and French (e.g. `Montant (EUR)`, `Amount EUR`,
  `N° pièce`, `Voucher`, `Fournisseur`, `Vendor`, `Justificatif`, `Receipt`);
- a header row placed after up to 9 title rows; columns in any order; extra columns.

Two columns or two sheets with the same meaning are refused (`AMBIGUOUS_COLUMN`,
`AMBIGUOUS_SHEET`) rather than resolved arbitrarily. For each file, the header row and
the map "field -> column letter and original header" are recorded (`aurum trace` shows
both the original header and the field it was read as).

Amount formats are **not** varied: `1.234,50` written as text is still rejected, because
`1,234` could mean one thousand or one point two.
