"""Read service: the one place where views get their data.

The API, the Streamlit dashboard, the CSV exports and the assistant tools all call these
functions. They only translate results of finance.py, exceptions.py and provenance.py into
the Pydantic models of schemas.py: no figure is computed here, so no view can disagree
with another.
"""

from decimal import Decimal

from sqlalchemy import Connection, func, select

from aurum import db
from aurum.exceptions import (
    list_documents_charged_twice,
    list_line_overruns,
    list_overruns,
    list_row_exceptions,
)
from aurum.finance import (
    ProjectFinancials,
    count_excluded_rows,
    effective_rows,
    listing_period_conditions,
    load_budget_line_usage,
    load_project_financials,
    project_conditions,
    summarize_portfolio,
)
from aurum.money import cents_to_decimal
from aurum.provenance import active_version, import_history, trace_row
from aurum.schemas import (
    BudgetLine,
    ExceptionItem,
    ExceptionReport,
    Expense,
    FilterOptions,
    ImportedFile,
    LineOverrun,
    Overrun,
    PortfolioSummary,
    ProjectDetail,
    ProjectSummary,
    ScopeInfo,
    SharedDocument,
    Totals,
    Trace,
    TraceCell,
)
from aurum.scope import ALL, Scope

MAX_PAGE = 1000


def money(cents: int | None) -> Decimal | None:
    return None if cents is None else cents_to_decimal(cents)


def scope_info(scope: Scope) -> ScopeInfo:
    return ScopeInfo(
        filters=scope.as_dict(), description=scope.describe(), budget_note=scope.budget_note
    )


def data_version(conn: Connection) -> str:
    """Changes whenever an import, a replacement or a review changes the data.

    Used to invalidate cached screens and assistant answers after a new import."""
    parts = [
        conn.execute(select(func.max(db.import_batch.c.id))).scalar() or 0,
        conn.execute(select(func.max(db.row_review.c.id))).scalar() or 0,
        conn.execute(select(func.max(db.replacement.c.id))).scalar() or 0,
    ]
    return "-".join(str(p) for p in parts)


def project_summary(p: ProjectFinancials) -> ProjectSummary:
    return ProjectSummary(
        project_id=p.project_id,
        project_name=p.project_name,
        donor=p.donor,
        programme=p.programme,
        country=p.country,
        sector=p.sector,
        currency=p.currency,
        budget=money(p.budget_cents),
        retained=money(p.retained_cents),
        balance=money(p.balance_cents),
        overrun=money(p.overrun_cents),
        utilization_pct=p.utilization,
        status=p.status.value,
        budget_cents=p.budget_cents,
        retained_cents=p.retained_cents,
    )


def portfolio(conn: Connection, scope: Scope = ALL) -> PortfolioSummary:
    projects = load_project_financials(conn, scope)
    totals = [
        Totals(
            currency=t.currency,
            project_count=t.project_count,
            budget=money(t.budget_cents),
            retained=money(t.retained_cents),
            balance=money(t.balance_cents),
            overrun=money(t.overrun_cents),
            utilization_pct=t.utilization,
            budget_cents=t.budget_cents,
            retained_cents=t.retained_cents,
        )
        for t in summarize_portfolio(projects)
    ]
    return PortfolioSummary(
        scope=scope_info(scope),
        totals=totals,
        projects=[project_summary(p) for p in projects],
        rows_not_in_totals=count_excluded_rows(conn, scope),
        data_version=data_version(conn),
    )


def project_detail(conn: Connection, project_id: str, scope: Scope = ALL) -> ProjectDetail | None:
    project_id = project_id.strip().upper()
    match = [p for p in load_project_financials(conn, scope) if p.project_id == project_id]
    version = active_version(conn, project_id)
    if not match or version is None:
        return None
    lines = [
        BudgetLine(
            line_code=x.line_code,
            label=x.label,
            budget=money(x.budget_cents),
            retained=money(x.retained_cents),
            balance=money(x.balance_cents),
            utilization_pct=x.utilization,
            source=x.budget_cell,
        )
        for x in load_budget_line_usage(conn, project_id, scope)
    ]
    return ProjectDetail(
        scope=scope_info(scope),
        project=project_summary(match[0]),
        start_date=version.start_date,
        end_date=version.end_date,
        active_file_id=version.file_id,
        active_file_name=version.file_name,
        active_file_sha256=version.sha256,
        budget_cell=version.budget_cell,
        budget_lines=lines,
        issue_count=len({e.row_id for e in list_row_exceptions(conn, project_id, scope=scope)}),
    )


def expenses(
    conn: Connection,
    scope: Scope = ALL,
    decision: str | None = None,
    limit: int | None = MAX_PAGE,
    offset: int = 0,
) -> list[Expense]:
    """Expense rows of active versions in the scope, with effective decision and source.

    `limit=None` returns everything (used by exports only)."""
    rows = effective_rows()
    r, f = db.expense_row.c, db.source_file.c
    query = (
        select(
            r.id,
            f.project_id,
            r.reference,
            r.expense_date,
            r.supplier,
            r.category,
            r.amount_cents,
            r.currency,
            r.document_ref,
            rows.c.import_decision,
            rows.c.decision,
            rows.c.counted,
            f.id.label("file_id"),
            f.file_name,
            r.sheet_name,
            r.row_number,
        )
        .join(rows, rows.c.id == r.id)
        .join(db.source_file, f.id == r.file_id)
        .join(db.project, db.project.c.active_file_id == f.id)
        .join(db.project_version, db.project_version.c.file_id == f.id)
        .where(*project_conditions(scope), *listing_period_conditions(rows, scope))
        .order_by(f.project_id, r.row_number)
        .offset(max(0, offset))
    )
    if decision:
        query = query.where(rows.c.decision == decision)
    if limit is not None:
        query = query.limit(max(1, min(limit, MAX_PAGE)))
    return [
        Expense(
            row_id=x.id,
            project_id=x.project_id,
            reference=x.reference,
            expense_date=x.expense_date,
            supplier=x.supplier,
            category=x.category,
            amount=money(x.amount_cents),
            amount_cents=x.amount_cents,
            currency=x.currency,
            document_ref=x.document_ref,
            import_decision=x.import_decision,
            decision=x.decision,
            counted_in_totals=x.counted == 1,
            file_id=x.file_id,
            file_name=x.file_name,
            sheet_name=x.sheet_name,
            row_number=x.row_number,
            excel_location=f"{x.file_name} > {x.sheet_name}!row {x.row_number}",
        )
        for x in conn.execute(query)
    ]


def exception_report(
    conn: Connection, scope: Scope = ALL, severity: str | None = None
) -> ExceptionReport:
    items = [
        ExceptionItem(
            row_id=e.row_id,
            project_id=e.project_id,
            excel_location=e.excel_location,
            reference=e.reference,
            rule_code=e.rule_code,
            severity=e.severity,
            message=e.message,
            observed=e.observed,
            import_decision=e.import_decision,
            decision=e.decision,
            reviewed=e.reviewed,
            effect_on_totals=e.impact,
            proposed_action=e.action,
        )
        for e in list_row_exceptions(conn, scope.project_id, severity, scope)
    ]
    overruns = [
        Overrun(
            project_id=p.project_id,
            currency=p.currency,
            budget=money(p.budget_cents),
            retained=money(p.retained_cents),
            overrun=money(p.overrun_cents),
        )
        for p in list_overruns(conn, scope)
    ]
    shared = [
        SharedDocument(
            supplier=d.supplier,
            document_ref=d.document_ref,
            amount=money(d.amount_cents),
            currency=d.currency,
            occurrences=[f"{p} row #{rid} (Excel row {n})" for p, rid, n in d.occurrences],
        )
        for d in list_documents_charged_twice(conn, scope)
    ]
    lines = [
        LineOverrun(
            project_id=x.project_id,
            line_code=x.line_code,
            budget=money(x.budget_cents),
            retained=money(x.retained_cents),
            overrun=money(x.overrun_cents),
            source=x.source,
        )
        for x in list_line_overruns(conn, scope)
    ]
    return ExceptionReport(
        scope=scope_info(scope),
        row_issues=items,
        overruns=overruns,
        shared_documents=shared,
        line_overruns=lines,
    )


def imports(conn: Connection) -> list[ImportedFile]:
    return [
        ImportedFile(
            batch_id=r.batch_id,
            started_at=r.started_at,
            file_id=r.file_id,
            file_name=r.file_name,
            project_id=r.project_id,
            outcome=r.outcome,
            outcome_code=r.outcome_code,
            message=r.message,
            sha256=r.sha256,
        )
        for r in import_history(conn)
    ]


def trace(conn: Connection, row_id: int) -> Trace | None:
    traces = trace_row(conn, row_id)
    if not traces:
        return None
    t = traces[0]
    return Trace(
        row_id=t.row_id,
        project_id=t.project_id,
        reference=t.reference,
        import_decision=t.import_decision,
        decision=t.decision,
        counted_in_totals=t.counted_in_totals,
        amount=money(t.amount_cents),
        currency=t.currency,
        excel_location=t.excel_location,
        file_path=t.file_path,
        sha256=t.sha256,
        batch_id=t.batch_id,
        imported_at=t.imported_at,
        cells=[
            TraceCell(
                column=c["column"],
                header=c["header"] or "",
                field=c.get("field"),
                value=c["value"],
                formula=c.get("formula"),
            )
            for c in t.raw_cells
        ],
        issues=[
            {"rule_code": a, "severity": b, "message": c, "observed": d} for a, b, c, d in t.issues
        ],
        reviews=[
            {"decision": a, "reason": b, "operator": c, "reviewed_at": d}
            for a, b, c, d in t.reviews
        ],
    )


def filter_options(conn: Connection) -> FilterOptions:
    v = db.project_version.c
    active = select(v).join(db.project, db.project.c.active_file_id == v.file_id).subquery()

    def distinct(column) -> list[str]:
        return [x for x in conn.execute(select(column).distinct().order_by(column)).scalars()]

    dates = conn.execute(
        select(
            func.min(db.expense_row.c.expense_date), func.max(db.expense_row.c.expense_date)
        ).join(db.project, db.project.c.active_file_id == db.expense_row.c.file_id)
    ).first()
    return FilterOptions(
        programmes=distinct(active.c.programme),
        donors=distinct(active.c.donor),
        countries=distinct(active.c.country),
        sectors=distinct(active.c.sector),
        projects=distinct(active.c.project_id),
        first_expense_date=dates[0],
        last_expense_date=dates[1],
    )
