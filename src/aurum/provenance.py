"""Traceability queries: where does a figure come from, and what happened to every row."""

import json
from dataclasses import dataclass

from sqlalchemy import Connection, and_, case, func, select

from aurum import db
from aurum.finance import effective_rows, load_project_financials
from aurum.rules import Decision


@dataclass(frozen=True)
class RowTrace:
    row_id: int
    project_id: str
    reference: str | None
    import_decision: str
    decision: str  # effective decision (after human review, if any)
    amount_cents: int | None
    currency: str | None
    counted_in_totals: bool
    batch_id: int
    imported_at: str
    file_id: int
    file_name: str
    file_path: str
    sha256: str
    sheet_name: str
    row_number: int
    raw_cells: list[dict]
    issues: list[tuple[str, str, str, str]]  # (rule_code, severity, message, observed)
    reviews: list[tuple[str, str, str, str]]  # (decision, reason, operator, reviewed_at)

    @property
    def excel_location(self) -> str:
        return f"{self.file_name} > {self.sheet_name}!row {self.row_number}"


def trace_expense(conn: Connection, project_id: str, reference: str) -> list[RowTrace]:
    """Every stored row with this reference (letter case ignored), in every imported
    version of the project."""
    r, f = db.expense_row.c, db.source_file.c
    return _traces(
        conn,
        (
            f.project_id == project_id.strip().upper(),
            func.lower(r.reference) == reference.strip().lower(),
        ),
    )


def trace_reference(conn: Connection, reference: str) -> list[RowTrace]:
    """Every stored row with this reference in any project (letter case ignored)."""
    r = db.expense_row.c
    return _traces(conn, (func.lower(r.reference) == reference.strip().lower(),))


def trace_row(conn: Connection, row_id: int) -> list[RowTrace]:
    """One stored row by its id, as listed by `aurum exceptions`."""
    return _traces(conn, (db.expense_row.c.id == row_id,))


def _traces(conn: Connection, conditions: tuple) -> list[RowTrace]:
    rows = effective_rows()
    r, f, b = db.expense_row.c, db.source_file.c, db.import_batch.c
    query = (
        select(
            r.id,
            r.reference,
            r.decision.label("import_decision"),
            rows.c.decision.label("effective"),
            rows.c.counted,
            r.amount_cents,
            r.currency,
            r.sheet_name,
            r.row_number,
            r.raw_json,
            f.id.label("file_id"),
            f.file_name,
            f.file_path,
            f.sha256,
            f.project_id,
            b.id.label("batch_id"),
            b.started_at,
            (f.id == db.project.c.active_file_id).label("is_active"),
        )
        .join(rows, rows.c.id == r.id)
        .join(db.source_file, db.source_file.c.id == r.file_id)
        .join(db.import_batch, db.import_batch.c.id == f.batch_id)
        .outerjoin(db.project, db.project.c.project_id == f.project_id)
        .where(*conditions)
        .order_by(f.id, r.row_number)
    )
    return [_row_trace(conn, row) for row in conn.execute(query)]


def _row_trace(conn: Connection, row) -> RowTrace:
    issue, review = db.row_issue.c, db.row_review.c
    issues = [
        (i.rule_code, i.severity, i.message, i.observed)
        for i in conn.execute(
            select(db.row_issue).where(issue.expense_row_id == row.id).order_by(issue.id)
        )
    ]
    reviews = [
        (v.decision, v.reason, v.operator, v.reviewed_at)
        for v in conn.execute(
            select(db.row_review).where(review.expense_row_id == row.id).order_by(review.id)
        )
    ]
    return RowTrace(
        row_id=row.id,
        project_id=row.project_id,
        reference=row.reference,
        import_decision=row.import_decision,
        decision=row.effective,
        amount_cents=row.amount_cents,
        currency=row.currency,
        counted_in_totals=bool(row.is_active) and row.counted == 1,
        batch_id=row.batch_id,
        imported_at=row.started_at,
        file_id=row.file_id,
        file_name=row.file_name,
        file_path=row.file_path,
        sha256=row.sha256,
        sheet_name=row.sheet_name,
        row_number=row.row_number,
        raw_cells=json.loads(row.raw_json),
        issues=issues,
        reviews=reviews,
    )


ROW_STORING_OUTCOMES = ("imported", "replacement")


@dataclass(frozen=True)
class FileReconciliation:
    file_id: int
    file_name: str
    project_id: str | None
    outcome: str
    is_active: bool
    rows_in_sheet: int | None  # counted by the Excel reader at import time
    rows_stored: int  # counted in the database now
    accepted: int
    pending: int
    rejected: int
    duplicate: int
    empty: int
    accepted_cents: int  # counted amount after human review (what the totals use)
    reviewed: int  # rows decided by a human review
    reviewed_accepted: int = 0  # pending at import, accepted by review
    reviewed_rejected: int = 0  # pending at import, rejected by review

    @property
    def stores_rows(self) -> bool:
        return self.outcome in ROW_STORING_OUTCOMES

    @property
    def check(self) -> str:
        """OK when every Excel row was stored with exactly one decision.

        Files that store no row by design (unchanged, conflict, rejected) show '-'.
        """
        if not self.stores_rows:
            return "-"
        decided = self.accepted + self.pending + self.rejected + self.duplicate + self.empty
        balanced = self.rows_in_sheet == self.rows_stored == decided
        return "OK" if balanced else "MISMATCH"


def reconcile_files(conn: Connection, batch_id: int | None = None) -> list[FileReconciliation]:
    """Per file: rows in the Excel sheet = rows stored = accepted + pending + rejected
    + duplicate + empty. The first figure comes from the reader, the others from the
    database, so a lost or extra row shows as MISMATCH."""
    rows = effective_rows()
    r, f = rows.c, db.source_file.c

    def count_of(decision: Decision):
        return func.sum(case((r.import_decision == decision.value, 1), else_=0))

    query = (
        select(
            f.id,
            f.file_name,
            f.project_id,
            f.outcome,
            f.rows_in_sheet,
            (f.id == db.project.c.active_file_id).label("is_active"),
            func.count(r.id).label("rows_stored"),
            count_of(Decision.ACCEPTED).label("accepted"),
            count_of(Decision.PENDING).label("pending"),
            count_of(Decision.REJECTED).label("rejected"),
            count_of(Decision.DUPLICATE).label("duplicate"),
            count_of(Decision.EMPTY).label("empty"),
            func.sum(case((r.counted == 1, r.amount_cents), else_=0)).label("accepted_cents"),
            func.sum(
                case((and_(r.reviewed == 1, r.decision == Decision.ACCEPTED.value), 1), else_=0)
            ).label("reviewed_accepted"),
            func.sum(
                case((and_(r.reviewed == 1, r.decision == Decision.REJECTED.value), 1), else_=0)
            ).label("reviewed_rejected"),
            func.sum(r.reviewed).label("reviewed"),
        )
        .select_from(db.source_file)
        .outerjoin(rows, r.file_id == f.id)
        .outerjoin(db.project, db.project.c.project_id == f.project_id)
        .group_by(f.id)
        .order_by(f.id)
    )
    if batch_id is not None:
        query = query.where(f.batch_id == batch_id)
    return [
        FileReconciliation(
            file_id=row.id,
            file_name=row.file_name,
            project_id=row.project_id,
            outcome=row.outcome,
            is_active=bool(row.is_active),
            rows_in_sheet=row.rows_in_sheet,
            rows_stored=row.rows_stored,
            accepted=row.accepted or 0,
            pending=row.pending or 0,
            rejected=row.rejected or 0,
            duplicate=row.duplicate or 0,
            empty=row.empty or 0,
            accepted_cents=row.accepted_cents or 0,
            reviewed=row.reviewed or 0,
            reviewed_accepted=row.reviewed_accepted or 0,
            reviewed_rejected=row.reviewed_rejected or 0,
        )
        for row in conn.execute(query)
    ]


@dataclass(frozen=True)
class TotalsCheck:
    project_id: str
    report_cents: int  # retained expenses as computed by finance.py (SQL)
    file_cents: int  # recomputed here in plain Python from the raw tables
    foreign_currency_rows: int = 0  # accepted rows whose currency is not the project's

    @property
    def ok(self) -> bool:
        return self.report_cents == self.file_cents and self.foreign_currency_rows == 0


def check_report_against_files(conn: Connection) -> list[TotalsCheck]:
    """Cross-check the report with an independent recomputation.

    The report uses finance.py (one SQL query with a subquery for reviews). This check
    reads the raw tables (expense rows, reviews, active versions) and recomputes each
    project's retained expenses with a plain Python loop: latest review wins, accepted
    rows in the project currency count. Shared code would hide a shared mistake, so none
    of the finance.py queries is reused here.
    """
    active = {
        row.file_id: (row.project_id, row.currency)
        for row in conn.execute(
            select(
                db.project_version.c.file_id,
                db.project_version.c.project_id,
                db.project_version.c.currency,
            ).join(db.project, db.project.c.active_file_id == db.project_version.c.file_id)
        )
    }
    latest_review: dict[int, tuple[int, str]] = {}
    for review in conn.execute(
        select(db.row_review.c.id, db.row_review.c.expense_row_id, db.row_review.c.decision)
    ):
        known = latest_review.get(review.expense_row_id)
        if known is None or review.id > known[0]:
            latest_review[review.expense_row_id] = (review.id, review.decision)
    totals = {project_id: 0 for project_id, _ in active.values()}
    foreign = {project_id: 0 for project_id, _ in active.values()}
    r = db.expense_row.c
    for row in conn.execute(select(r.id, r.file_id, r.decision, r.amount_cents, r.currency)):
        if row.file_id not in active:
            continue
        project_id, currency = active[row.file_id]
        decision = latest_review.get(row.id, (0, row.decision))[1]
        if decision != Decision.ACCEPTED.value:
            continue
        if row.currency == currency:
            totals[project_id] += row.amount_cents
        else:
            foreign[project_id] += 1
    return [
        TotalsCheck(
            p.project_id,
            p.retained_cents,
            totals.get(p.project_id, 0),
            foreign.get(p.project_id, 0),
        )
        for p in load_project_financials(conn)
    ]


def latest_batch_id(conn: Connection) -> int | None:
    return conn.execute(select(func.max(db.import_batch.c.id))).scalar()


def import_history(conn: Connection) -> list:
    f, b = db.source_file.c, db.import_batch.c
    query = (
        select(
            b.id.label("batch_id"),
            b.started_at,
            f.id.label("file_id"),
            f.file_name,
            f.project_id,
            f.outcome,
            f.outcome_code,
            f.message,
            f.sha256,
        )
        .join(db.import_batch, b.id == f.batch_id)
        .order_by(f.id)
    )
    return list(conn.execute(query))


def active_version(conn: Connection, project_id: str):
    """Metadata of the active file version of a project (None if not imported)."""
    v, f = db.project_version.c, db.source_file.c
    return conn.execute(
        select(v.file_id, v.start_date, v.end_date, v.budget_cell, f.file_name, f.sha256)
        .join(db.project, db.project.c.active_file_id == v.file_id)
        .join(db.source_file, f.id == v.file_id)
        .where(v.project_id == project_id)
    ).first()
