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
| Retained expenses | Sum of the **accepted** expense rows of the project's **active** workbook version. |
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

Every row of the `Expenses` sheet receives exactly **one** decision. Only `accepted` rows
are counted.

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
| `AMOUNT_NEGATIVE` | pending | Negative amount (credit note?) - needs review. |
| `CURRENCY_MISMATCH` | pending | Currency different from the project currency (only EUR projects exist for now): isolated, never added to totals. |
| `DATE_OUT_OF_PERIOD` | pending | Date outside the project start/end dates. |
| `DOCUMENT_MISSING` | pending | No supporting document reference: not eligible until justified. |
| `SUPPLIER_MISSING` | pending | No supplier. |
| `REFERENCE_REUSED` | pending | Same reference (letter case ignored) used on another row with different values: **both** rows wait for review, because nothing tells which one is right. |
| `DUPLICATE_EXACT` | info | Exact copy of an earlier row (same reference, date, supplier, category, amount, currency, document; letter case and spacing ignored): the copy is set to `duplicate`, the first occurrence keeps its own decision. |
| `REFERENCE_ON_REJECTED_ROW` | info | Valid row whose reference also appears on a rejected row (a correction, or a second expense?). |
| `CATEGORY_MISSING` | info | No category. The row can still be accepted. |
| `ROW_HIDDEN` | info | Row hidden in Excel. It is imported like any other row, never ignored. |

A flagged row is **a point to check, never evidence of fraud**.

Every cell of the row is kept in the provenance, including values in columns without a
header and the text of formulas.

Not yet implemented (milestone 2): unknown budget-line or category references against a
reference list, column-name variants, cross-file duplicates, manual validation of pending
rows (which will be logged like replacements).

## 5. Files, versions and re-imports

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

## 6. Reconciliation

For each file that stores rows, `aurum reconcile` checks that

```
rows in the Excel sheet = rows stored = accepted + pending + rejected + duplicate + empty
```

The first figure is counted by the Excel reader at import time and saved with the file;
the others are counted in the database afterwards. A lost or extra row therefore shows
as `MISMATCH`.

A second check compares, for each project, the retained expenses of the report
(`finance.py`) with the accepted amount of its active file (reconciliation query). The two
figures come from independent queries and must be equal. `aurum reconcile` exits with
code 1 if any check fails.

## 7. Reference case (milestone 1)

| Project | Budget | Rows in the workbook | Retained | Balance | Utilization |
|---|---:|---|---:|---:|---:|
| A `AGR-SN-001` | 10,000.00 | 4,000.00 + 3,500.00 + exact duplicate of the 4,000.00 row | 7,500.00 | 2,500.00 | 75.00% |
| B `AGR-KE-002` | 5,000.00 | 3,000.00 + 2,500.00 + one row with amount `N/A` | 5,500.00 | -500.00 (overrun 500.00) | 110.00% |
| C `ENE-PE-003` | 0.00 | none | 0.00 | 0.00 | n/a |
| **Portfolio EUR** | **15,000.00** | | **13,000.00** | **2,000.00** | **86.67%** |

86.67% = 13,000 / 15,000, rounded half-up. An average of the project rates would give a
different (and wrong) figure. These numbers are asserted by `tests/test_import_reference.py`
and `tests/test_cli.py`.
