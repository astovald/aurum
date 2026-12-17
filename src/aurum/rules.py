"""Validation rules for expense rows. Each row receives exactly one explicit decision.

Decisions (what enters the totals):
- ACCEPTED   counted in retained expenses (it may still carry INFO alerts)
- PENDING    not counted; needs a human review (e.g. missing supporting document)
- REJECTED   not counted; blocking error in the row (e.g. invalid amount)
- DUPLICATE  not counted; exact copy of an earlier row of the same file
- EMPTY      not counted; the row has no value at all

Severity of an individual issue:
- BLOCKING  -> the row is REJECTED
- PENDING   -> the row is PENDING (unless also blocking)
- INFO      -> informative alert only, the row can still be ACCEPTED

A flagged row is a point to check, never evidence of fraud.
"""

from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

from aurum.excel_reader import SourceRow, as_date, as_text
from aurum.money import AmountError, parse_amount_cents

SUPPORTED_CURRENCIES = frozenset({"EUR"})


class Decision(StrEnum):
    ACCEPTED = "accepted"
    PENDING = "pending"
    REJECTED = "rejected"
    DUPLICATE = "duplicate"
    EMPTY = "empty"


class Severity(StrEnum):
    BLOCKING = "blocking"
    PENDING = "pending"
    INFO = "info"


@dataclass(frozen=True)
class Issue:
    rule_code: str
    severity: Severity
    message: str
    observed: str


@dataclass(frozen=True)
class ProjectContext:
    project_id: str
    currency: str
    start_date: date
    end_date: date
    # comparison keys of the approved budget lines; None when the file has no Budget sheet
    budget_line_keys: frozenset[str] | None = None


@dataclass
class CheckedRow:
    source: SourceRow
    decision: Decision
    issues: list[Issue] = field(default_factory=list)
    reference: str = ""
    expense_date: date | None = None
    supplier: str = ""
    category: str = ""
    amount_cents: int | None = None
    currency: str = ""
    document_ref: str = ""
    duplicate_of_row: int | None = None  # Excel row number of the first occurrence

    def reference_key(self) -> str:
        return comparison_key(self.reference)

    def identity(self) -> tuple:
        """Values compared to detect an exact duplicate (letter case and spacing ignored)."""
        return (
            self.reference_key(),
            self.expense_date,
            comparison_key(self.supplier),
            comparison_key(self.category),
            self.amount_cents,
            self.currency,
            comparison_key(self.document_ref),
        )

    def add(self, code: str, severity: Severity, message: str, observed: object = "") -> None:
        self.issues.append(
            Issue(code, severity, message, "" if observed is None else str(observed))
        )


def comparison_key(text: str) -> str:
    """'  EXP  a-1 ' and 'exp a-1' compare equal: spacing and letter case are ignored."""
    return " ".join(text.split()).casefold()


def check_rows(rows: list[SourceRow], project: ProjectContext) -> list[CheckedRow]:
    """Apply row rules, then the rules that compare rows with each other."""
    checked = [check_row(row, project) for row in rows]
    _flag_duplicates(checked)
    _flag_references_of_rejected_rows(checked)
    return checked


def check_row(row: SourceRow, project: ProjectContext) -> CheckedRow:
    if row.is_empty():
        return CheckedRow(source=row, decision=Decision.EMPTY)
    if _looks_like_total(row):
        total = CheckedRow(source=row, decision=Decision.REJECTED)
        total.add(
            "TOTAL_ROW",
            Severity.BLOCKING,
            "totals or subtotal row inside the expense table; it is not an expense",
            _first_text(row),
        )
        return total
    result = CheckedRow(source=row, decision=Decision.ACCEPTED)
    result.reference = as_text(row.value("reference"))
    result.supplier = as_text(row.value("supplier"))
    result.category = as_text(row.value("category"))
    result.currency = as_text(row.value("currency")).upper()
    result.document_ref = as_text(row.value("document_ref"))
    result.expense_date = as_date(row.value("date"))

    _check_required_fields(result)
    _check_amount(result)
    _check_currency(result, project)
    _check_period(result, project)
    _check_budget_line(result, project)
    _check_supporting_information(result)
    result.decision = _decide(result.issues)
    return result


def _first_text(row: SourceRow) -> str:
    return next((as_text(c.value) for c in row.cells if as_text(c.value)), "")


def _looks_like_total(row: SourceRow) -> bool:
    """'Total', 'Sous-total'... written in the first filled text cell of the row."""
    first = comparison_key(_first_text(row))
    return any(
        first == label or first.startswith(label + " ") or first.startswith(label + ":")
        for label in TOTAL_LABELS
    )


def _check_required_fields(result: CheckedRow) -> None:
    if not result.reference:
        result.add("REFERENCE_MISSING", Severity.BLOCKING, "no expense reference")
    if result.expense_date is None:
        result.add(
            "DATE_INVALID",
            Severity.BLOCKING,
            "missing or unreadable date (expected a date cell or YYYY-MM-DD text)",
            result.source.value("date"),
        )


def _check_amount(result: CheckedRow) -> None:
    cell = result.source.cell("amount")
    raw = None if cell is None else cell.value
    if raw is None and cell is not None and cell.formula:
        result.add(
            "AMOUNT_INVALID",
            Severity.BLOCKING,
            "formula without a calculated value: open and save the file in Excel",
            cell.formula,
        )
        return
    try:
        cents = parse_amount_cents(raw)
    except AmountError as exc:
        result.add("AMOUNT_INVALID", Severity.BLOCKING, str(exc), raw)
        return
    result.amount_cents = cents
    if cents == 0:
        result.add("AMOUNT_ZERO", Severity.BLOCKING, "amount is zero", raw)
    elif cents < 0:
        result.add(
            "AMOUNT_NEGATIVE", Severity.PENDING, "negative amount (credit note?) needs review", raw
        )


def _check_currency(result: CheckedRow, project: ProjectContext) -> None:
    if not result.currency:
        result.add("CURRENCY_MISSING", Severity.BLOCKING, "no currency")
    elif result.currency != project.currency:
        result.add(
            "CURRENCY_MISMATCH",
            Severity.PENDING,
            f"not the project currency ({project.currency}); isolated, never added to totals",
            result.currency,
        )


def _check_period(result: CheckedRow, project: ProjectContext) -> None:
    expense_date = result.expense_date
    if expense_date and not project.start_date <= expense_date <= project.end_date:
        result.add(
            "DATE_OUT_OF_PERIOD",
            Severity.PENDING,
            f"date outside project period {project.start_date} to {project.end_date}",
            expense_date,
        )


def _check_budget_line(result: CheckedRow, project: ProjectContext) -> None:
    """With a Budget sheet, every expense must be charged to an approved budget line."""
    keys = project.budget_line_keys
    if keys is None:
        if not result.category:
            result.add("CATEGORY_MISSING", Severity.INFO, "no expense category")
        return
    if comparison_key(result.category) not in keys:
        result.add(
            "UNKNOWN_BUDGET_LINE",
            Severity.PENDING,
            "category is not one of the approved budget lines",
            result.category,
        )


PLACEHOLDER_DOCUMENTS = frozenset(
    {
        "n/a",
        "na",
        "n.a.",
        "-",
        "--",
        "?",
        "x",
        "0",
        "none",
        "nil",
        "tbc",
        "tbd",
        "pending",
        "missing",
        "to come",
        "aucun",
        "néant",
        "neant",
        "à venir",
        "a venir",
        "manquant",
    }
)
TOTAL_LABELS = ("total", "subtotal", "sub-total", "sous-total", "sous total", "grand total")


def _check_supporting_information(result: CheckedRow) -> None:
    if comparison_key(result.document_ref) in PLACEHOLDER_DOCUMENTS:
        result.add(
            "DOCUMENT_MISSING",
            Severity.PENDING,
            "placeholder instead of a supporting document reference",
            result.document_ref,
        )
    elif not result.document_ref:
        result.add("DOCUMENT_MISSING", Severity.PENDING, "no supporting document reference")
    if not result.supplier:
        result.add("SUPPLIER_MISSING", Severity.PENDING, "no supplier")
    if result.source.hidden:
        result.add("ROW_HIDDEN", Severity.INFO, "row is hidden in Excel; it is still imported")


def _flag_duplicates(rows: list[CheckedRow]) -> None:
    first_by_identity: dict[tuple, CheckedRow] = {}
    first_by_reference: dict[str, CheckedRow] = {}
    for row in rows:
        if row.decision in (Decision.EMPTY, Decision.REJECTED):
            continue
        original = first_by_identity.get(row.identity())
        if original is not None:
            _mark_duplicate(row, original)
            continue
        first_by_identity[row.identity()] = row
        same_reference = first_by_reference.setdefault(row.reference_key(), row)
        if same_reference is not row:
            _mark_reference_reused(row, same_reference)


def _mark_duplicate(row: CheckedRow, original: CheckedRow) -> None:
    row.decision = Decision.DUPLICATE
    row.duplicate_of_row = original.source.row_number
    row.add(
        "DUPLICATE_EXACT",
        Severity.INFO,
        f"exact copy of row {original.source.row_number}; not counted twice",
        row.reference,
    )


def _mark_reference_reused(row: CheckedRow, other: CheckedRow) -> None:
    """Same reference, different values: nothing tells which one is right,
    so both rows wait for a human review."""
    for current, counterpart in ((row, other), (other, row)):
        current.add(
            "REFERENCE_REUSED",
            Severity.PENDING,
            f"reference also used on row {counterpart.source.row_number} with different values",
            current.reference,
        )
        current.decision = _decide(current.issues)


def _flag_references_of_rejected_rows(rows: list[CheckedRow]) -> None:
    """A valid row sharing its reference with a rejected row may be its correction,
    or a second expense: worth a look, without blocking it."""
    rejected = {
        r.reference_key(): r for r in rows if r.decision is Decision.REJECTED and r.reference
    }
    for row in rows:
        other = rejected.get(row.reference_key())
        if other is not None and row.decision is not Decision.REJECTED:
            row.add(
                "REFERENCE_ON_REJECTED_ROW",
                Severity.INFO,
                f"reference also used on rejected row {other.source.row_number}",
                row.reference,
            )


def _decide(issues: list[Issue]) -> Decision:
    severities = {issue.severity for issue in issues}
    if Severity.BLOCKING in severities:
        return Decision.REJECTED
    if Severity.PENDING in severities:
        return Decision.PENDING
    return Decision.ACCEPTED


# What each rule means for the totals, and what a reviewer should do about it.
# Shown by `aurum exceptions`. Wording is deliberately neutral: an alert is not an accusation.
RULE_GUIDANCE: dict[str, tuple[str, str]] = {
    "REFERENCE_MISSING": ("not counted", "Add the expense reference in the source file."),
    "DATE_INVALID": ("not counted", "Correct the date in the source file (date cell)."),
    "AMOUNT_INVALID": ("not counted", "Correct the amount in the source file."),
    "AMOUNT_ZERO": ("not counted", "Remove the row or enter the real amount."),
    "CURRENCY_MISSING": ("not counted", "Enter the currency of the expense."),
    "AMOUNT_NEGATIVE": (
        "not counted until reviewed",
        "Check whether it is a credit note; accept or reject with a reason.",
    ),
    "CURRENCY_MISMATCH": (
        "not counted (isolated)",
        "Ask for the amount in the project currency with its exchange rate.",
    ),
    "DATE_OUT_OF_PERIOD": (
        "not counted until reviewed",
        "Check eligibility dates; accept only if an extension applies.",
    ),
    "DOCUMENT_MISSING": (
        "not counted until reviewed",
        "Obtain the supporting document, then accept with its reference.",
    ),
    "SUPPLIER_MISSING": ("not counted until reviewed", "Identify the supplier."),
    "UNKNOWN_BUDGET_LINE": (
        "not counted until reviewed",
        "Re-allocate to an approved budget line, or accept with a reason.",
    ),
    "REFERENCE_REUSED": (
        "both rows not counted until reviewed",
        "Find out which row is right; accept one and reject the other.",
    ),
    "DUPLICATE_EXACT": (
        "copy not counted",
        "No action needed unless it is a real second expense, which then needs its own reference.",
    ),
    "REFERENCE_ON_REJECTED_ROW": (
        "counted (alert only)",
        "Check whether this row corrects the rejected one.",
    ),
    "CATEGORY_MISSING": ("counted (alert only)", "Add the expense category."),
    "TOTAL_ROW": (
        "not counted",
        "No action: totals rows are recognised and never counted. "
        "Keeping totals outside the expense table avoids this alert.",
    ),
    "ROW_HIDDEN": ("counted (alert only)", "Check why the row is hidden in Excel."),
}
