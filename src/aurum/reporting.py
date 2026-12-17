"""Plain-text rendering for the command line.

AURUM's own wording is ASCII. Text copied from workbooks (sheet names, headers, labels)
is printed as it is, after removing control characters: accented names display correctly
in a UTF-8 terminal; when output is redirected, characters the target encoding cannot hold
are replaced, never silently changed into something else.

Rendering never computes figures: it only formats what finance.py and provenance.py return.
Text coming from workbooks is untrusted: invisible and control characters are replaced
before printing.
"""

import unicodedata
from collections import Counter

from aurum import SYNTHETIC_DATA_NOTICE
from aurum.benchmark import BenchmarkRun
from aurum.compare import Comparison
from aurum.exceptions import LineOverrun, RowException, SharedDocument
from aurum.finance import BudgetLineUsage, BudgetStatus, PortfolioTotals, ProjectFinancials
from aurum.importer import BatchResult
from aurum.money import format_amount, format_money, format_percent
from aurum.provenance import FileReconciliation, RowTrace, TotalsCheck
from aurum.scope import ALL, Scope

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
    scope: Scope = ALL,
) -> str:
    out = [
        "AURUM - Portfolio report",
        f"[{SYNTHETIC_DATA_NOTICE}]",
        f"Database: {db_label}",
        f"Scope: {clean(scope.describe())}.",
        scope.budget_note,
        "Retained = sum of accepted expense rows (active file version, after review).",
        "",
    ]
    if not projects:
        if scope != ALL:
            return "\n".join([*out, "No project in this scope. Change or remove the filters."])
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
        " + rejected + duplicate + empty (decisions at import)",
        "Review columns: pending rows later accepted (+) or rejected (-) by a person.",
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
            f"+{i.reviewed_accepted}/-{i.reviewed_rejected}",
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
        "Review",
        "Counted amount",
        "Check",
    ]
    out += _table(headers, rows, right={0, 5, 6, 7, 8, 9, 10, 11, 12, 13})
    out.append(
        "Counted amount = accepted rows after review, in the project currency, of active "
        "files: what the totals use. "
        "'unchanged'/'conflict'/'rejected' files store no rows (check '-')."
    )
    return "\n".join(out)


def render_totals_check(checks: list[TotalsCheck]) -> str:
    """Report figure vs reconciliation figure, computed by two independent queries."""
    if not checks:
        return "Report vs files: no project."
    failed = [c for c in checks if not c.ok]
    if not failed:
        return (
            f"Report vs files: OK for all {len(checks)} projects (retained expenses equal an "
            "independent recomputation from the raw rows and reviews)."
        )
    lines = [f"Report vs files: MISMATCH for {len(failed)} project(s):"]
    lines += [
        f"  {clean(c.project_id)}: report {format_amount(c.report_cents)}"
        f" vs independent recomputation {format_amount(c.file_cents)}"
        + (
            f"; {c.foreign_currency_rows} accepted row(s) in another currency"
            if c.foreign_currency_rows
            else ""
        )
        for c in failed
    ]
    return "\n".join(lines)


def render_trace(title: str, traces: list[RowTrace]) -> str:
    if not traces:
        return f"No stored row for {clean(title)}."
    out = [f"Trace for {clean(title)}"]
    for t in traces:
        amount = (
            "-"
            if t.amount_cents is None
            else format_money(t.amount_cents, clean(t.currency or "?"))
        )
        decision = t.import_decision
        if t.decision != t.import_decision:
            decision += f" at import -> {t.decision} after review"
        out += [
            "",
            f"  Row id          : #{t.row_id}",
            f"  Decision        : {decision} | counted in totals: "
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
        for decision_, reason, operator, at in t.reviews:
            out.append(
                f"  Review          : {decision_} by {clean(operator)} at {at}: {clean(reason)}"
            )
    return "\n".join(out)


def _render_cell(row_number: int, cell: dict) -> str:
    header = clean(cell["header"]) or "(no header)"
    field = cell.get("field")
    if field and field != cell["header"]:
        header += f" [{field}]"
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


def render_exceptions(
    rows: list[RowException],
    overruns: list[ProjectFinancials],
    shared: list[SharedDocument],
    line_overruns: list[LineOverrun] | None = None,
) -> str:
    out = [
        "AURUM - Exceptions (active file versions)",
        f"[{SYNTHETIC_DATA_NOTICE}]",
        "An exception is a point to check, never evidence of fraud.",
        "",
    ]
    by_severity = Counter(e.severity for e in rows)
    summary = ", ".join(f"{n} {s}" for s, n in sorted(by_severity.items())) or "none"
    out.append(f"Row issues: {len(rows)} ({summary})")
    table = [
        [
            f"#{e.row_id}",
            clean(e.project_id),
            f"{clean(e.sheet_name)}!{e.row_number}",
            e.severity,
            e.rule_code,
            _short(clean(e.observed), 24),
            e.impact,
            e.action,
        ]
        for e in rows
    ]
    out += _table(
        [
            "Row",
            "Project",
            "Excel",
            "Severity",
            "Rule",
            "Observed",
            "Effect on totals",
            "Proposed action",
        ],
        table,
        right=set(),
    )
    out += ["", f"Budget overruns: {len(overruns)}"]
    out += [
        f"  {clean(p.project_id)}: retained {format_money(p.retained_cents, p.currency)} for a "
        f"budget of {format_money(p.budget_cents, p.currency)} "
        f"(over by {format_money(p.overrun_cents, p.currency)}). "
        "Check the eligibility of the latest expenses or a budget amendment."
        for p in overruns
    ]
    line_overruns = line_overruns or []
    out += ["", f"Budget lines over their approved amount: {len(line_overruns)}"]
    out += [
        f"  {clean(x.project_id)} / {clean(x.line_code)}: retained "
        f"{format_amount(x.retained_cents)} for {format_amount(x.budget_cents)} "
        f"(over by {format_amount(x.overrun_cents)}, {clean(x.source)})"
        for x in line_overruns
    ]
    out += ["", f"Same document counted on several rows: {len(shared)}"]
    for doc in shared:
        where = ", ".join(f"{clean(p)} row #{rid} (Excel row {n})" for p, rid, n in doc.occurrences)
        out.append(
            f"  {clean(doc.supplier)} / {clean(doc.document_ref)} / "
            f"{format_money(doc.amount_cents, doc.currency)}: {where}. "
            "Check that one invoice is not charged twice, or document the split."
        )
    out += [
        "",
        "Trace a row: aurum trace --row ID | Review a pending row: "
        "aurum review ID --accept|--reject --reason TEXT",
    ]
    return "\n".join(out)


def _short(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 3] + "..."


def render_comparison(result: Comparison) -> str:
    out = [f"Compare {clean(result.file_name)} with the active version"]
    if result.status != "different":
        project = clean(result.project_id or "-")
        return "\n".join([*out, f"  {result.status}: {clean(result.message)} ({project})"])
    out += [
        f"  Project  : {clean(result.project_id)}",
        f"  Budget   : {format_amount(result.budget_before)} -> "
        f"{format_amount(result.budget_after)}",
        f"  Retained : {format_amount(result.retained_before)} (active version, after reviews)"
        f" -> {format_amount(result.retained_after)} (new version, before any review)",
    ]
    if result.reviews_dropped:
        out.append(
            f"  Reviews  : {result.reviews_dropped} human review(s) of the active version "
            "would no longer apply after a replacement"
        )
    for change in result.project_changes:
        out.append(f"  Project field changed: {clean(change)}")
    for change in result.budget_line_changes:
        out.append(f"  Budget {clean(change)}")
    out.append(
        f"  Rows     : {len(result.changes)} change(s) "
        "(matched by reference and occurrence; rows without reference by content)"
    )
    for change in result.changes:
        details = "; ".join(clean(d) for d in change.details)
        out.append(
            f"    {change.kind:<8} {clean(change.reference)}" + (f"  {details}" if details else "")
        )
    out.append(
        "Nothing was imported. To switch versions deliberately: "
        'aurum import FILE --replace --reason "..."'
    )
    return "\n".join(out)


def render_project(
    project: ProjectFinancials, version, lines: list[BudgetLineUsage], issue_count: int
) -> str:
    out = [
        f"Project {clean(project.project_id)} - {clean(project.project_name)}",
        f"[{SYNTHETIC_DATA_NOTICE}]",
        f"  Donor / programme : {clean(project.donor)} / {clean(project.programme)}",
        f"  Country / sector  : {clean(project.country)} / {clean(project.sector)}",
        f"  Period            : {version.start_date} to {version.end_date} "
        "(budget covers the whole period)",
        f"  Active file       : #{version.file_id} {clean(version.file_name)}, "
        f"budget cell {clean(version.budget_cell)}",
        f"  Budget            : {format_money(project.budget_cents, project.currency)}",
        f"  Retained          : {format_money(project.retained_cents, project.currency)}",
        f"  Balance           : {format_money(project.balance_cents, project.currency)}",
        f"  Utilization       : {format_percent(project.utilization)}  ({_status_text(project)})",
        f"  Row issues        : {issue_count} (aurum exceptions --project "
        f"{clean(project.project_id)})",
    ]
    if not lines:
        return "\n".join([*out, "  No Budget sheet: no budget lines to show."])
    rows = [
        [
            clean(x.line_code),
            clean(x.label),
            format_amount(x.budget_cents),
            format_amount(x.retained_cents),
            format_amount(x.balance_cents),
            format_percent(x.utilization),
            clean(x.budget_cell),
        ]
        for x in lines
    ]
    out += [
        "",
        *_table(
            ["Line", "Label", "Budget", "Retained", "Balance", "Utilization", "Source"],
            rows,
            right={2, 3, 4, 5},
        ),
    ]
    return "\n".join(out)


def render_benchmark(folder, runs: list[BenchmarkRun], env: dict[str, str]) -> str:
    out = [
        f"Benchmark: import of {clean(folder)} into a new temporary SQLite database",
        "Environment: " + ", ".join(f"{k} {clean(v)}" for k, v in env.items()),
    ]
    rows = [
        [
            str(n),
            str(r.files),
            str(r.rows),
            f"{r.seconds:.2f}",
            f"{r.files / r.seconds:.1f}" if r.seconds else "-",
            f"{r.rows / r.seconds:.0f}" if r.seconds else "-",
            "-" if r.peak_python_mb is None else f"{r.peak_python_mb:.0f}",
            "OK" if r.checks_ok else "MISMATCH",
            ", ".join(f"{n} {o}" for o, n in sorted(r.outcomes.items())),
        ]
        for n, r in enumerate(runs, start=1)
    ]
    out += _table(
        [
            "Run",
            "Files",
            "Rows",
            "Seconds",
            "Files/s",
            "Rows/s",
            "Peak MB (Python)",
            "Checks",
            "Outcomes",
        ],
        rows,
        right={0, 1, 2, 3, 4, 5, 6},
    )
    if runs:
        best = min(r.seconds for r in runs)
        worst = max(r.seconds for r in runs)
        out.append(
            f"Wall time: best {best:.2f} s, worst {worst:.2f} s over {len(runs)} run(s). "
            "Valid for this machine and data set only."
        )
    return "\n".join(out)


def render_answer(answer) -> str:
    out = [
        f"Ask Aurum ({answer.mode} mode) [{SYNTHETIC_DATA_NOTICE}]",
        "",
        clean_block(answer.text),
    ]
    if answer.figures:
        out += ["", "Verified figures (computed by AURUM, not by the model):"]
        out += [f"  {clean(f.label)}: {f.display()}  [{clean(f.source)}]" for f in answer.figures]
    if answer.sources:
        out += ["", "Sources:"] + [f"  {clean(s)}" for s in dict.fromkeys(answer.sources)]
    if answer.tool_calls:
        out += ["", "Tools used: " + ", ".join(clean(c["tool"]) for c in answer.tool_calls)]
    out += [f"Warning: {clean(w)}" for w in answer.warnings]
    return "\n".join(out)


def clean_block(text: str) -> str:
    """Like clean(), but keeps line breaks of a multi-line answer."""
    return "\n".join(clean(line) for line in (text or "").splitlines())


def render_evaluation(result: dict) -> str:
    out = [
        f"Assistant evaluation - mode: {result['mode']}",
        f"Passed {result['passed']}/{result['questions']} | figures exact "
        f"{result['figures_exact']} | sources cited {result['sources_cited']} | behaviour "
        f"{result['behaviour_ok']} | unverified numbers in text "
        f"{result['unverified_numbers_in_text']} | offline fallbacks "
        f"{result['offline_fallbacks']}",
    ]
    rows = [
        [
            d["id"],
            d["language"],
            "yes" if d["passed"] else "NO",
            *(
                "ok" if d[k] else "FAIL"
                for k in ("behaviour_ok", "tool_ok", "figures_ok", "sources_ok", "text_ok")
            ),
            str(d["unverified_numbers"]),
            "yes" if d["fallback_used"] else "-",
        ]
        for d in result["details"]
    ]
    out += _table(
        [
            "Q",
            "Lang",
            "Passed",
            "Behaviour",
            "Tool",
            "Figures",
            "Sources",
            "Text",
            "Unverified #",
            "Fallback",
        ],
        rows,
        right={8},
    )
    return "\n".join(out)
