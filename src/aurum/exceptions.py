"""Exceptions: everything a reviewer should look at, with its effect on the totals.

Three kinds:
- row issues stored at import (one entry per issue, active file versions only);
- budget overruns, computed from finance.py (never stored, always current);
- the same supporting document counted on several rows (computed across files);
- budget lines over their approved amount.

An exception is a point to check, never evidence of fraud.
"""

from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import Connection, select

from aurum import db
from aurum.finance import (
    UNALLOCATED,
    ProjectFinancials,
    effective_rows,
    listing_period_conditions,
    load_budget_line_usage,
    load_project_financials,
    project_conditions,
)
from aurum.rules import RULE_GUIDANCE, comparison_key
from aurum.scope import ALL, Scope


@dataclass(frozen=True)
class RowException:
    row_id: int
    project_id: str
    file_name: str
    sheet_name: str
    row_number: int
    reference: str | None
    rule_code: str
    severity: str
    message: str
    observed: str
    import_decision: str
    decision: str  # effective decision
    reviewed: bool
    impact: str
    action: str

    @property
    def excel_location(self) -> str:
        return f"{self.file_name} > {self.sheet_name}!row {self.row_number}"


def list_row_exceptions(
    conn: Connection,
    project_id: str | None = None,
    severity: str | None = None,
    scope: Scope = ALL,
) -> list[RowException]:
    """Issues of the active versions in the scope. With a period, rows dated in the
    period are shown, and so are rows without a readable date (they cannot be placed in
    any period, and they need attention)."""
    rows = effective_rows()
    r, f, i = db.expense_row.c, db.source_file.c, db.row_issue.c
    query = (
        select(
            r.id,
            f.project_id,
            f.file_name,
            r.sheet_name,
            r.row_number,
            r.reference,
            i.rule_code,
            i.severity,
            i.message,
            i.observed,
            rows.c.import_decision,
            rows.c.decision,
            rows.c.reviewed,
        )
        .select_from(db.row_issue)
        .join(db.expense_row, r.id == i.expense_row_id)
        .join(rows, rows.c.id == r.id)
        .join(db.source_file, f.id == r.file_id)
        .join(db.project, db.project.c.active_file_id == f.id)  # active versions only
        .join(db.project_version, db.project_version.c.file_id == f.id)
        .where(*project_conditions(scope))
        .order_by(f.project_id, r.row_number, i.id)
    )
    query = query.where(*listing_period_conditions(rows, scope))
    if project_id:
        query = query.where(f.project_id == project_id.strip().upper())
    if severity:
        query = query.where(i.severity == severity)
    return [_row_exception(row) for row in conn.execute(query)]


def _row_exception(row) -> RowException:
    impact, action = RULE_GUIDANCE.get(row.rule_code, ("see rule", "Review the row."))
    if row.reviewed:
        impact = f"reviewed: {row.decision}"
        action = "Done (see aurum trace --row for the reason)."
    return RowException(
        row_id=row.id,
        project_id=row.project_id,
        file_name=row.file_name,
        sheet_name=row.sheet_name,
        row_number=row.row_number,
        reference=row.reference,
        rule_code=row.rule_code,
        severity=row.severity,
        message=row.message,
        observed=row.observed,
        import_decision=row.import_decision,
        decision=row.decision,
        reviewed=bool(row.reviewed),
        impact=impact,
        action=action,
    )


def list_overruns(conn: Connection, scope: Scope = ALL) -> list[ProjectFinancials]:
    return [p for p in load_project_financials(conn, scope) if p.overrun_cents > 0]


@dataclass(frozen=True)
class SharedDocument:
    """The same document, supplier and amount, counted on more than one row: in two
    projects, or twice in one project under different references."""

    supplier: str
    document_ref: str
    amount_cents: int
    currency: str
    occurrences: list[tuple[str, int, int]]  # (project_id, row_id, excel row number)


def list_documents_charged_twice(conn: Connection, scope: Scope = ALL) -> list[SharedDocument]:
    """Groups are found across ALL active versions, then kept when at least one occurrence
    is in the scope: filtering on one project must not hide that its invoice is also
    counted in another project. The period does not apply: a document counted twice is a
    point to check whatever the dates."""
    rows = effective_rows()
    r, f = db.expense_row.c, db.source_file.c
    query = (
        select(
            f.project_id, r.id, r.row_number, r.supplier, r.document_ref, r.amount_cents, r.currency
        )
        .join(rows, rows.c.id == r.id)
        .join(db.source_file, f.id == r.file_id)
        .join(db.project, db.project.c.active_file_id == f.id)
        .join(db.project_version, db.project_version.c.file_id == f.id)
        .where(
            rows.c.counted == 1,
            r.document_ref.is_not(None),
        )
    )
    in_scope = {
        p.project_id
        for p in load_project_financials(
            conn,
            Scope(
                programme=scope.programme,
                donor=scope.donor,
                country=scope.country,
                sector=scope.sector,
                project_id=scope.project_id,
            ),
        )
    }
    groups: dict[tuple, list] = defaultdict(list)
    first_seen: dict[tuple, tuple[str, str]] = {}
    for row in conn.execute(query):
        key = (
            comparison_key(row.supplier or ""),
            comparison_key(row.document_ref),
            row.amount_cents,
            row.currency,
        )
        groups[key].append((row.project_id, row.id, row.row_number))
        first_seen.setdefault(key, (row.supplier or "", row.document_ref))
    return [
        SharedDocument(first_seen[key][0], first_seen[key][1], key[2], key[3], sorted(items))
        for key, items in sorted(groups.items(), key=lambda kv: kv[1])
        if len(items) > 1 and any(project in in_scope for project, _, _ in items)
    ]


@dataclass(frozen=True)
class LineOverrun:
    project_id: str
    line_code: str
    budget_cents: int
    retained_cents: int
    source: str

    @property
    def overrun_cents(self) -> int:
        return self.retained_cents - self.budget_cents


def list_line_overruns(conn: Connection, scope: Scope = ALL) -> list[LineOverrun]:
    """Approved budget lines whose counted expenses exceed the line amount."""
    result = []
    for project in load_project_financials(conn, scope):
        for line in load_budget_line_usage(conn, project.project_id, scope):
            if line.line_code != UNALLOCATED and line.retained_cents > line.budget_cents:
                result.append(
                    LineOverrun(
                        project.project_id,
                        line.line_code,
                        line.budget_cents,
                        line.retained_cents,
                        line.budget_cell,
                    )
                )
    return result
