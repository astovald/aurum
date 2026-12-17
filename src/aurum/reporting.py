"""Plain-text rendering for the command line. ASCII only, so any Windows console works.

Rendering never computes figures: it only formats what finance.py and provenance.py return.
Text coming from workbooks is untrusted: invisible and control characters are replaced
before printing.
"""

import unicodedata

from aurum import SYNTHETIC_DATA_NOTICE
from aurum.finance import BudgetStatus, PortfolioTotals, ProjectFinancials
from aurum.importer import BatchResult
from aurum.money import format_amount, format_money, format_percent
from aurum.provenance import FileReconciliation, RowTrace, TotalsCheck

# Cc: control characters (terminal escape sequences), Cf: invisible format characters
# (e.g. bidirectional overrides that reorder text), Zl/Zp: line and paragraph separators.
_UNSAFE_CATEGORIES = {"Cc", "Cf", "Zl", "Zp"}


def clean(value: object) -> str:
    """Make untrusted cell text safe to print on one line, as it really is."""
    text = "" if value is None else str(value)
    return "".join(" " if unicodedata.category(ch) in _UNSAFE_CATEGORIES else ch for ch in text)


def _table(headers: list[str], rows: list[list[str]], right: set[int]) -> list[str]:
    widths = [
        max(len(h), *(len(r[i]) for r in rows)) if rows else len(h) for i, h in enumerate(headers)
    ]

    def line(cells: list[str]) -> str:
        return "  ".join(
            c.rjust(widths[i]) if i in right else c.ljust(widths[i]) for i, c in enumerate(cells)
        ).rstrip()

    return [line(headers), line(["-" * w for w in widths]), *(line(r) for r in rows)]


def render_portfolio(
    projects: list[ProjectFinancials],
    totals: list[PortfolioTotals],
    excluded: dict[str, int],
    db_label: str,
) -> str:
    out = [
        "AURUM - Portfolio report",
        f"[{SYNTHETIC_DATA_NOTICE}]",
        f"Database: {db_label}",
        "Scope: all imported projects, all dates. Budget = approved budget for the whole",
        "project duration. Retained = sum of accepted expense rows (active file version).",
        "",
    ]
    if not projects:
        return "\n".join([*out, "No project imported yet. Run: aurum import <folder>"])
    rows = [
        [
            clean(p.project_id),
            clean(p.sector),
            clean(p.country),
            p.currency,
            format_amount(p.budget_cents),
            format_amount(p.retained_cents),
            format_amount(p.balance_cents),
            format_percent(p.utilization),
            _status_text(p),
        ]
        for p in projects
    ]
    headers = [
        "Project",
        "Sector",
        "Country",
        "Cur.",
        "Budget",
        "Retained",
        "Balance",
        "Utilization",
        "Status",
    ]
    out += _table(headers, rows, right={4, 5, 6, 7})
    out.append("")
    for t in totals:
        out.append(
            f"Portfolio {t.currency} ({t.project_count} projects): "
            f"budget {format_money(t.budget_cents, t.currency)} | "
            f"retained {format_money(t.retained_cents, t.currency)} | "
            f"balance {format_money(t.balance_cents, t.currency)} | "
            f"utilization {format_percent(t.utilization)}"
        )
        if t.overrun_cents:
            out.append(
                f"  of which overruns: {format_money(t.overrun_cents, t.currency)} "
                "(already netted in the balance above)"
            )
    out.append("Utilization = retained / budget, computed on totals (not an average of %).")
    excluded_text = ", ".join(f"{n} {d}" for d, n in sorted(excluded.items())) or "none"
    out.append(f"Rows not in totals (active files): {excluded_text}. See: aurum reconcile")
    return "\n".join(out)


def _status_text(p: ProjectFinancials) -> str:
    """Wording only: the status itself is decided in finance.ProjectFinancials.status."""
    if p.status is BudgetStatus.OVER_BUDGET:
        return f"OVER BUDGET by {format_money(p.overrun_cents, p.currency)}"
    if p.status is BudgetStatus.NO_BUDGET:
        return "No budget (rate not computable)"
    return "Within budget"


def render_import(result: BatchResult) -> str:
    out = [f"Import batch #{result.batch_id}", f"[{SYNTHETIC_DATA_NOTICE}]"]
    rows = [
        [
            str(f.file_id),
            clean(f.file_name),
            clean(f.project_id or "-"),
            f.outcome,
            f.code or "-",
            clean(f.message),
        ]
        for f in result.files
    ]
    out += _table(["File#", "File", "Project", "Outcome", "Code", "Detail"], rows, right={0})
    out += [f"Skipped: {clean(entry)}" for entry in result.skipped]
    return "\n".join(out)


def render_reconciliation(items: list[FileReconciliation]) -> str:
    out = [
        "Reconciliation by file: rows in Excel sheet = rows stored = accepted + pending"
        " + rejected + duplicate + empty"
    ]
    rows = [
        [
            str(i.file_id),
            clean(i.file_name),
            clean(i.project_id or "-"),
            i.outcome,
            "yes" if i.is_active else "no",
            "-" if i.rows_in_sheet is None else str(i.rows_in_sheet),
            str(i.rows_stored),
            str(i.accepted),
            str(i.pending),
            str(i.rejected),
            str(i.duplicate),
            str(i.empty),
            format_amount(i.accepted_cents),
            i.check,
        ]
        for i in items
    ]
    headers = [
        "File#",
        "File",
        "Project",
        "Outcome",
        "Active",
        "In sheet",
        "Stored",
        "Acc.",
        "Pend.",
        "Rej.",
        "Dup.",
        "Empty",
        "Accepted amt",
        "Check",
    ]
    out += _table(headers, rows, right={0, 5, 6, 7, 8, 9, 10, 11, 12})
    out.append(
        "Only accepted rows of active files feed the totals. "
        "'unchanged'/'conflict'/'rejected' files store no rows (check '-')."
    )
    return "\n".join(out)


def render_totals_check(checks: list[TotalsCheck]) -> str:
    """Report figure vs reconciliation figure, computed by two independent queries."""
    if not checks:
        return "Report vs files: no project."
    failed = [c for c in checks if not c.ok]
    if not failed:
        return f"Report vs files: OK for all {len(checks)} projects (retained = accepted amount)."
    lines = [f"Report vs files: MISMATCH for {len(failed)} project(s):"]
    lines += [
        f"  {clean(c.project_id)}: report {format_amount(c.report_cents)}"
        f" vs file {format_amount(c.file_cents)}"
        for c in failed
    ]
    return "\n".join(lines)


def render_trace(project_id: str, reference: str, traces: list[RowTrace]) -> str:
    if not traces:
        return f"No stored row with reference {clean(reference)} for project {clean(project_id)}."
    out = [f"Trace for {clean(project_id)} / {clean(reference)}"]
    for t in traces:
        amount = (
            "-"
            if t.amount_cents is None
            else format_money(t.amount_cents, clean(t.currency or "?"))
        )
        out += [
            "",
            f"  Decision        : {t.decision} | counted in totals: "
            f"{'yes' if t.counted_in_totals else 'no'}",
            f"  Amount (parsed) : {amount}",
            f"  Excel source    : {clean(t.excel_location)}",
            f"  File path       : {clean(t.file_path)}",
            f"  File SHA-256    : {t.sha256}",
            f"  Import          : batch #{t.batch_id} at {t.imported_at}, file #{t.file_id}",
            "  Original cells  :",
        ]
        out += [_render_cell(t.row_number, c) for c in t.raw_cells]
        for code, severity, message, observed in t.issues:
            out.append(
                f"  Issue           : [{severity}] {code} - {clean(message)}"
                f" (observed: {clean(observed)!r})"
            )
    return "\n".join(out)


def _render_cell(row_number: int, cell: dict) -> str:
    header = clean(cell["header"]) or "(no header)"
    text = f"    {cell['column']}{row_number} {header} = {clean(repr(cell['value']))}"
    if "formula" in cell:
        text += f"  [formula {clean(cell['formula'])}]"
    return text


def render_history(rows: list) -> str:
    table_rows = [
        [
            str(r.batch_id),
            r.started_at,
            str(r.file_id),
            clean(r.file_name),
            clean(r.project_id or "-"),
            r.outcome,
            (r.sha256 or "-")[:12],
        ]
        for r in rows
    ]
    headers = ["Batch", "Started (UTC)", "File#", "File", "Project", "Outcome", "SHA-256"]
    return "\n".join(["Import history", *_table(headers, table_rows, right={0, 2})])
