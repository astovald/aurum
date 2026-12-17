"""AURUM Streamlit dashboard (local only: `aurum dashboard` binds it to 127.0.0.1).

Every figure on these pages comes from aurum.service (the single read layer shared with
the API, the exports and the assistant): the dashboard formats, it never computes.
Service results are not cached, so a new import or a review shows at the next rerun;
only the database engine is cached (st.cache_resource, keyed by the database path).

Text found in workbooks is untrusted: it is shown in tables or with st.text, or escaped
before any element that renders Markdown. No HTML is ever built from data.

Launch: `aurum dashboard` (127.0.0.1 only). Direct launch from the repository root reads
.streamlit/config.toml, which also pins the address to 127.0.0.1:
    streamlit run src/aurum/dashboard/app.py -- --db PATH
(database path: --db argument, else AURUM_DB_PATH, else var/aurum.sqlite).
"""

import dataclasses
import re
import sys
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

import streamlit as st
from sqlalchemy import Engine

from aurum import SYNTHETIC_DATA_NOTICE, service
from aurum.config import load_settings
from aurum.dashboard import ask_page
from aurum.dashboard.components import (
    fmt_amount,
    fmt_pct,
    md_escape,
    plain,
    show_scope,
    show_table,
    status_text,
)
from aurum.dashboard.theme import PAGE_TITLE, apply_theme
from aurum.db import create_db_engine
from aurum.exports import EXPORTS, export_csv
from aurum.importer import BatchResult, ReplacementRequest, import_paths
from aurum.indicators import INDICATORS
from aurum.review import ReviewDecision, ReviewError, review_row
from aurum.schemas import ProjectDetail, ProjectSummary, Totals, Trace
from aurum.scope import Scope, ScopeError

UPLOAD_ROOT = Path("var/uploads")
DECISIONS = ["accepted", "pending", "rejected", "duplicate", "empty"]
SEVERITIES = ["blocking", "pending", "info"]
REVIEW_MESSAGE_KEY = "review_message"
FRAUD_NOTE = (
    "An exception is a point to check, never evidence of fraud: it may have a perfectly "
    "legitimate explanation, which a person documents with a review or a corrected file."
)


# --- database ------------------------------------------------------------------------------


def db_path_from_argv(argv: list[str]) -> Path:
    """`--db PATH` (or `--db=PATH`) after `--`, else AURUM_DB_PATH, else the default."""
    for index, arg in enumerate(argv):
        if arg == "--db" and index + 1 < len(argv):
            return Path(argv[index + 1])
        if arg.startswith("--db="):
            return Path(arg.removeprefix("--db="))
    return load_settings().db_path


@st.cache_resource
def get_engine(db_path: str) -> Engine:
    return create_db_engine(Path(db_path))


# --- sidebar -------------------------------------------------------------------------------


def choice(label: str, values: list[str], key: str) -> str | None:
    """A sidebar selectbox whose first option, None, means 'no filter'."""
    return st.sidebar.selectbox(
        label,
        [None, *values],
        format_func=lambda v: "All" if v is None else plain(v),
        key=key,
    )


def sidebar_scope(engine: Engine) -> Scope | None:
    """The filters shown in the sidebar, as one Scope (None when they are invalid)."""
    with engine.connect() as conn:
        options = service.filter_options(conn)
    st.sidebar.header("Filters")
    if options.first_expense_date and options.last_expense_date:
        st.sidebar.caption(
            f"Expense dates in the data: {options.first_expense_date.isoformat()} to "
            f"{options.last_expense_date.isoformat()}"
        )
    start = st.sidebar.date_input(
        "Period start (expense date)", value=None, format="YYYY-MM-DD", key="filter_start"
    )
    end = st.sidebar.date_input(
        "Period end (expense date)", value=None, format="YYYY-MM-DD", key="filter_end"
    )
    programme = choice("Programme", options.programmes, "filter_programme")
    donor = choice("Donor", options.donors, "filter_donor")
    country = choice("Country", options.countries, "filter_country")
    sector = choice("Sector", options.sectors, "filter_sector")
    try:
        return Scope(start, end, programme, donor, country, sector)
    except ScopeError as exc:
        st.sidebar.error("Invalid filters: " + md_escape(exc))
        return None


# --- overview ------------------------------------------------------------------------------


def show_totals(totals: Totals) -> None:
    cur = md_escape(totals.currency)
    st.subheader(f"Portfolio totals in {cur}")
    columns = st.columns(5)
    columns[0].metric(f"Budget ({cur})", fmt_amount(totals.budget))
    columns[1].metric(f"Retained ({cur})", fmt_amount(totals.retained))
    columns[2].metric(f"Balance ({cur})", fmt_amount(totals.balance))
    columns[3].metric("Utilization", fmt_pct(totals.utilization_pct))
    columns[4].metric(f"Overruns ({cur})", fmt_amount(totals.overrun))
    st.caption(
        f"{totals.project_count} project(s). Utilization = total retained / total budget "
        "(never an average of project rates). The balance nets overruns, so the sum of "
        "overruns is shown separately."
    )


def project_row(p: ProjectSummary) -> dict:
    cur = plain(p.currency)
    return {
        "Project": plain(p.project_id),
        "Name": plain(p.project_name),
        "Donor": plain(p.donor),
        "Programme": plain(p.programme),
        "Country": plain(p.country),
        "Sector": plain(p.sector),
        f"Budget ({cur})": fmt_amount(p.budget),
        f"Retained ({cur})": fmt_amount(p.retained),
        f"Balance ({cur})": fmt_amount(p.balance),
        "Utilization": fmt_pct(p.utilization_pct),
        "Status": status_text(p),
    }


def overview_page(engine: Engine, scope: Scope) -> None:
    st.title("Portfolio overview")
    with engine.connect() as conn:
        summary = service.portfolio(conn, scope)
    show_scope(summary.scope.description, summary.scope.budget_note, scope.has_period)
    if not summary.totals:
        st.info(
            "No project in this scope. Import workbooks (Import history page) or widen the filters."
        )
        return
    for totals in summary.totals:
        show_totals(totals)
    st.subheader("Projects")
    for totals in summary.totals:
        rows = [project_row(p) for p in summary.projects if p.currency == totals.currency]
        show_table(rows)
    st.subheader("Rows not in totals, by decision")
    show_table(
        [{"Decision": d, "Rows": n} for d, n in summary.rows_not_in_totals.items()],
        "Every row of the active versions is counted in the totals.",
    )
    st.caption(f"Data version {summary.data_version}. Figures computed by aurum.service.")


# --- projects ------------------------------------------------------------------------------


def budget_line_rows(detail: ProjectDetail) -> list[dict]:
    cur = plain(detail.project.currency)
    return [
        {
            "Line code": plain(line.line_code),
            "Label": plain(line.label),
            f"Budget ({cur})": fmt_amount(line.budget),
            f"Retained ({cur})": fmt_amount(line.retained),
            f"Balance ({cur})": fmt_amount(line.balance),
            "Utilization": fmt_pct(line.utilization_pct),
            "Source (Excel)": plain(line.source),
        }
        for line in detail.budget_lines
    ]


def show_project_detail(detail: ProjectDetail) -> None:
    p = detail.project
    cur = md_escape(p.currency)
    st.subheader(md_escape(f"{p.project_id} - {p.project_name}"))
    st.text("Status: " + status_text(p))
    columns = st.columns(4)
    columns[0].metric(f"Budget ({cur})", fmt_amount(p.budget))
    columns[1].metric(f"Retained ({cur})", fmt_amount(p.retained))
    columns[2].metric(f"Balance ({cur})", fmt_amount(p.balance))
    columns[3].metric("Utilization", fmt_pct(p.utilization_pct))
    st.text(
        "\n".join(
            [
                f"Donor: {plain(p.donor)} | Programme: {plain(p.programme)} | "
                f"Country: {plain(p.country)} | Sector: {plain(p.sector)}",
                f"Project period: {detail.start_date.isoformat()} to {detail.end_date.isoformat()}",
                f"Active file: {plain(detail.active_file_name)} (file #{detail.active_file_id})",
                f"File SHA-256: {plain(detail.active_file_sha256 or 'not recorded')}",
                f"Approved budget cell: {plain(detail.budget_cell)}",
                f"Rows with issues in this scope: {detail.issue_count}",
            ]
        )
    )
    st.subheader("Budget lines")
    show_table(budget_line_rows(detail), "This workbook has no Budget sheet.")
    if any(line.line_code == "(unallocated)" for line in detail.budget_lines):
        st.info(
            "The (unallocated) line holds expenses accepted by review on no approved budget "
            "line: it is shown so that the lines always add up to the retained expenses."
        )


def expense_rows(expenses: list) -> list[dict]:
    return [
        {
            "Row id": e.row_id,
            "Reference": plain(e.reference or ""),
            "Date": e.expense_date.isoformat() if e.expense_date else "",
            "Supplier": plain(e.supplier or ""),
            "Category": plain(e.category or ""),
            "Amount": fmt_amount(e.amount),
            "Currency": plain(e.currency or ""),
            "Import decision": e.import_decision,
            "Effective decision": e.decision,
            "Counted in totals": "yes" if e.counted_in_totals else "no",
            "Excel location": plain(e.excel_location),
        }
        for e in expenses
    ]


def show_trace(t: Trace) -> None:
    st.subheader(f"Excel source of row #{t.row_id}")
    st.text(
        "\n".join(
            [
                f"Excel location: {plain(t.excel_location)}",
                f"File: {plain(t.file_path)}",
                f"File SHA-256: {plain(t.sha256 or 'not recorded')}",
                f"Import batch #{t.batch_id} at {plain(t.imported_at)}",
                f"Amount: {fmt_amount(t.amount)} {plain(t.currency or '')}",
                f"Import decision: {t.import_decision} | effective decision: {t.decision} | "
                f"counted in totals: {'yes' if t.counted_in_totals else 'no'}",
            ]
        )
    )
    st.markdown("**Original cells**")
    show_table(
        [
            {
                "Column": plain(c.column),
                "Header": plain(c.header),
                "Field": plain(c.field or ""),
                "Value": plain("" if c.value is None else c.value),
                "Formula": plain(c.formula or ""),
            }
            for c in t.cells
        ]
    )
    st.markdown("**Issues**")
    show_table(
        [
            {
                "Rule": plain(i.get("rule_code")),
                "Severity": plain(i.get("severity")),
                "Message": plain(i.get("message")),
                "Observed value": plain(i.get("observed")),
            }
            for i in t.issues
        ],
        "No issue on this row.",
    )
    st.markdown("**Human reviews**")
    show_table(
        [
            {
                "Decision": plain(r.get("decision")),
                "Reason": plain(r.get("reason")),
                "Operator": plain(r.get("operator")),
                "Reviewed at": plain(r.get("reviewed_at")),
            }
            for r in t.reviews
        ],
        "No review of this row.",
    )


def show_project_expenses(engine: Engine, scope: Scope, project_id: str) -> None:
    st.subheader("Expense rows")
    decision = st.selectbox(
        "Show rows with effective decision",
        [None, *DECISIONS],
        format_func=lambda v: "All decisions" if v is None else v,
        key="project_decision",
    )
    project_scope = dataclasses.replace(scope, project_id=project_id)
    with engine.connect() as conn:
        expenses = service.expenses(conn, project_scope, decision=decision)
    show_table(expense_rows(expenses), "No expense row in this scope.")
    if len(expenses) >= service.MAX_PAGE:
        st.caption(f"First {service.MAX_PAGE} rows shown; the expenses export has them all.")
    row_id = st.selectbox(
        "Trace a row back to its Excel source",
        [None, *(e.row_id for e in expenses)],
        format_func=lambda v: "Choose a row id" if v is None else f"Row #{v}",
        key="trace_row",
    )
    if row_id is not None:
        with engine.connect() as conn:
            trace = service.trace(conn, row_id)
        if trace is None:
            st.error(f"Row #{row_id} not found.")
        else:
            show_trace(trace)


def projects_page(engine: Engine, scope: Scope) -> None:
    st.title("Projects")
    st.markdown("Drill-down: aggregate -> project -> expense row -> Excel source.")
    with engine.connect() as conn:
        ids = [p.project_id for p in service.portfolio(conn, scope).projects]
    if not ids:
        st.info("No project in this scope.")
        return
    project_id = st.selectbox("Project", ids, format_func=plain, key="project_select")
    with engine.connect() as conn:
        detail = service.project_detail(conn, project_id, scope)
    if detail is None:
        st.error("This project is not in the current scope.")
        return
    show_scope(detail.scope.description, detail.scope.budget_note, scope.has_period)
    show_project_detail(detail)
    show_project_expenses(engine, scope, project_id)


# --- import history ------------------------------------------------------------------------


WINDOWS_RESERVED = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{n}" for n in range(1, 10)),
    *(f"lpt{n}" for n in range(1, 10)),
}


def safe_upload_name(name: str) -> str | None:
    """Keep only the base file name of an upload (no folder, no drive, no '..'), with
    characters limited to letters, digits, space, dot, dash and underscore (no ':' that
    would write into an NTFS alternate stream, no reserved Windows device names)."""
    base = PurePosixPath(PureWindowsPath(name).name).name.strip()
    base = re.sub(r"[^\w .-]", "_", base, flags=re.ASCII).strip(" .")
    if not base or base.split(".")[0].lower() in WINDOWS_RESERVED:
        return None
    return base


def save_uploads(uploads: list) -> Path:
    """Write the uploaded files to var/uploads/<UTC timestamp>/ and return that folder."""
    folder = UPLOAD_ROOT / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    folder.mkdir(parents=True, exist_ok=False)
    saved: set[str] = set()
    for upload in uploads:
        name = safe_upload_name(upload.name)
        if name is None or name.lower() in saved:
            st.warning(
                "Skipped an upload with an unusable or repeated name: " + md_escape(upload.name)
            )
            continue
        (folder / name).write_bytes(upload.getvalue())
        saved.add(name.lower())
    return folder


def show_batch(result: BatchResult) -> None:
    st.success(f"Import batch #{result.batch_id}: {len(result.files)} file(s) processed.")
    show_table(
        [
            {
                "File": plain(f.file_name),
                "Project": plain(f.project_id or ""),
                "Outcome": f.outcome.value,
                "Code": plain(f.code or ""),
                "Message": plain(f.message),
            }
            for f in result.files
        ],
        "No file found.",
    )
    for name in result.skipped:
        st.text("Skipped (sub-folders are not imported): " + plain(name))


def run_import(engine: Engine, uploads: list, folder_text: str, replace: bool, reason: str):
    replacement = None
    if replace:
        try:
            replacement = ReplacementRequest(reason)
        except ValueError:
            st.error("A replacement needs a non-empty reason.")
            return
    paths: list[Path] = []
    if folder_text.strip():
        folder = Path(folder_text.strip())
        if not folder.exists():
            st.error("This folder does not exist: " + md_escape(folder))
            return
        paths.append(folder)
    if uploads:
        paths.append(save_uploads(uploads))
    if not paths:
        st.warning("Choose workbooks to upload or give a local folder path.")
        return
    show_batch(import_paths(engine, paths, load_settings().operator, replacement))


def import_form(engine: Engine) -> None:
    st.subheader("Import workbooks")
    with st.form("import_form"):
        uploads = st.file_uploader(
            "Workbooks to upload (.xlsx, several allowed)",
            type=["xlsx"],
            accept_multiple_files=True,
        )
        folder_text = st.text_input("Or a local folder path", key="import_folder")
        replace = st.checkbox(
            "Replace the active version of the projects (deliberate decision, logged)",
            key="import_replace",
        )
        reason = st.text_input(
            "Reason for the replacement (required to replace)", key="import_reason"
        )
        submitted = st.form_submit_button("Import")
    if submitted:
        run_import(engine, uploads or [], folder_text, replace, reason)


def imports_page(engine: Engine, scope: Scope) -> None:
    st.title("Import history")
    st.markdown(
        "Every file ever processed, with its outcome and SHA-256. A re-import never changes "
        "the totals; a different version needs an explicit, logged replacement."
    )
    import_form(engine)
    with engine.connect() as conn:
        history = service.imports(conn)
    st.subheader("Files processed")
    show_table(
        [
            {
                "Batch": f.batch_id,
                "Started at": plain(f.started_at),
                "File id": f.file_id,
                "File": plain(f.file_name),
                "Project": plain(f.project_id or ""),
                "Outcome": plain(f.outcome),
                "Code": plain(f.outcome_code or ""),
                "Message": plain(f.message or ""),
                "SHA-256": plain(f.sha256 or ""),
            }
            for f in history
        ],
        "No file imported yet.",
    )


# --- exceptions ----------------------------------------------------------------------------


def money_tables(rows_by_currency: dict[str, list[dict]]) -> None:
    if not rows_by_currency:
        st.text("None in this scope.")
    for rows in rows_by_currency.values():
        show_table(rows)


def overrun_tables(report, currencies: dict[str, str]) -> None:
    st.subheader("Projects over budget")
    tables: dict[str, list[dict]] = {}
    for o in report.overruns:
        cur = plain(o.currency)
        tables.setdefault(cur, []).append(
            {
                "Project": plain(o.project_id),
                f"Budget ({cur})": fmt_amount(o.budget),
                f"Retained ({cur})": fmt_amount(o.retained),
                "Status": f"OVER BUDGET by {fmt_amount(o.overrun)} {cur}",
            }
        )
    money_tables(tables)
    st.subheader("Budget lines over their approved amount")
    tables = {}
    for x in report.line_overruns:
        cur = plain(currencies.get(x.project_id, "?"))
        tables.setdefault(cur, []).append(
            {
                "Project": plain(x.project_id),
                "Line code": plain(x.line_code),
                f"Line budget ({cur})": fmt_amount(x.budget),
                f"Retained ({cur})": fmt_amount(x.retained),
                f"Overrun ({cur})": fmt_amount(x.overrun),
                "Source (Excel)": plain(x.source),
            }
        )
    money_tables(tables)


def shared_document_table(report) -> None:
    st.subheader("Documents counted on several rows")
    st.caption("It may be a legitimate split; it must be documented.")
    show_table(
        [
            {
                "Supplier": plain(d.supplier),
                "Document": plain(d.document_ref),
                "Amount": fmt_amount(d.amount),
                "Currency": plain(d.currency),
                "Counted on": plain("; ".join(d.occurrences)),
            }
            for d in report.shared_documents
        ],
        "None in this scope.",
    )


def row_issue_table(report) -> None:
    st.subheader(f"Rows to check ({len(report.row_issues)})")
    show_table(
        [
            {
                "Row id": i.row_id,
                "Project": plain(i.project_id),
                "Rule": plain(i.rule_code),
                "Severity": plain(i.severity),
                "Observed value": plain(i.observed),
                "Effect on totals": plain(i.effect_on_totals),
                "Proposed action": plain(i.proposed_action),
                "Effective decision": plain(i.decision),
                "Reviewed": "yes" if i.reviewed else "no",
                "Excel location": plain(i.excel_location),
                "Message": plain(i.message),
            }
            for i in report.row_issues
        ],
        "No row to check in this scope.",
    )


def record_review(engine: Engine, row_id: int, accept: bool, reason: str) -> None:
    decision = ReviewDecision.ACCEPT if accept else ReviewDecision.REJECT
    operator = load_settings().operator
    try:
        result = review_row(engine, row_id, decision, reason, operator)
    except ReviewError as exc:
        st.error("Review refused, nothing was recorded: " + md_escape(exc))
        return
    st.session_state[REVIEW_MESSAGE_KEY] = (
        f"Review #{result.review_id} recorded: row #{result.row_id} "
        f"{result.decision.value} by {md_escape(operator)}."
    )
    st.rerun()  # redraw every table with the new effective decision


def review_form(engine: Engine, pending: list) -> None:
    st.subheader("Review a pending row")
    st.markdown(
        "Only **pending** rows can be reviewed. The reason is mandatory and is logged with "
        "the operator name and the time; the imported decision is never modified."
    )
    if not pending:
        st.text("No pending row in this scope.")
        return
    labels = {
        e.row_id: plain(f"Row #{e.row_id} - {e.project_id} - {e.excel_location}") for e in pending
    }
    with st.form("review_form"):
        row_id = st.selectbox("Pending row", list(labels), format_func=labels.get, key="review_row")
        choice_ = st.radio("Decision", ["Accept", "Reject"], horizontal=True, key="review_decision")
        reason = st.text_area("Reason (mandatory, at least 3 characters)", key="review_reason")
        submitted = st.form_submit_button("Record the review")
    if submitted:
        record_review(engine, row_id, choice_ == "Accept", reason)


def exceptions_page(engine: Engine, scope: Scope) -> None:
    st.title("Exceptions")
    message = st.session_state.pop(REVIEW_MESSAGE_KEY, None)
    if message:
        st.success(message)
    st.info(FRAUD_NOTE)
    severity = st.selectbox(
        "Severity of row issues",
        [None, *SEVERITIES],
        format_func=lambda v: "All severities" if v is None else v,
        key="exception_severity",
    )
    with engine.connect() as conn:
        report = service.exception_report(conn, scope, severity)
        currencies = {p.project_id: p.currency for p in service.portfolio(conn, scope).projects}
        pending = service.expenses(conn, scope, decision="pending")
    show_scope(report.scope.description, report.scope.budget_note, scope.has_period)
    row_issue_table(report)
    overrun_tables(report, currencies)
    shared_document_table(report)
    review_form(engine, pending)


# --- reports -------------------------------------------------------------------------------


def reports_page(engine: Engine, scope: Scope) -> None:
    st.title("Reports and exports")
    show_scope(scope.describe(), scope.budget_note, scope.has_period)
    st.markdown(
        "Each export of projects, expenses, budget lines and exceptions covers **exactly the "
        "filters shown in the sidebar**, with the same figures as these pages (same service "
        "layer); imports and indicators are always complete. CSV in UTF-8 with BOM, comma "
        "separator, dot decimal, ISO dates; amounts also in integer cents; text starting "
        "with a formula character is prefixed with a quote."
    )
    with engine.connect() as conn:
        for name in EXPORTS:
            st.download_button(
                f"Download {name}.csv",
                export_csv(conn, name, scope).encode("utf-8-sig"),
                file_name=f"{name}.csv",
                mime="text/csv",
                key=f"export_{name}",
                on_click="ignore",
            )
    st.subheader("Indicator dictionary")
    show_table(
        [
            {
                "Indicator": i.name,
                "Definition": i.definition,
                "Formula": i.formula,
                "Unit": i.unit,
                "Implemented in": i.implemented_in,
                "Notes": i.notes,
            }
            for i in INDICATORS
        ]
    )


# --- layout --------------------------------------------------------------------------------


def ask_aurum_page(engine: Engine, scope: Scope) -> None:
    ask_page.render(engine, scope)


PAGES = {
    "Overview": overview_page,
    "Projects": projects_page,
    "Import history": imports_page,
    "Exceptions": exceptions_page,
    "Reports": reports_page,
    "Ask Aurum": ask_aurum_page,
}


def main() -> None:
    st.set_page_config(page_title=PAGE_TITLE, layout="wide")
    apply_theme()
    st.info(SYNTHETIC_DATA_NOTICE)
    db_path = db_path_from_argv(sys.argv)
    if not db_path.exists():
        st.error(
            f"No database at {plain(db_path)}. Check --db / AURUM_DB_PATH, or create it with "
            "'aurum import <folder>' first. Nothing was created."
        )
        st.stop()
    engine = get_engine(str(db_path.resolve()))
    st.sidebar.title("AURUM")
    page = st.sidebar.radio("Page", list(PAGES), key="page")
    scope = sidebar_scope(engine)
    st.sidebar.caption("Database: " + md_escape(db_path))
    if scope is None:
        st.error("The filters are invalid: correct them in the sidebar.")
        return
    PAGES[page](engine, scope)


if __name__ == "__main__":
    main()
