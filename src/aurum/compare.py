"""Compare a workbook with the active version of its project, without importing anything.

Used before a deliberate replacement (`aurum import --replace`): the reviewer sees which
rows were added, removed or changed, and how the budget and the retained total would move.
Rows are matched by reference (letter case and spacing ignored).
"""

from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import Connection, select

from aurum import db
from aurum.finance import load_project_financials
from aurum.importer import LoadedFile, load_file
from aurum.rules import Decision, ProjectContext, check_rows, comparison_key

COMPARED_FIELDS = (
    "expense_date",
    "supplier",
    "category",
    "amount_cents",
    "currency",
    "document_ref",
    "decision",
)


@dataclass
class RowChange:
    reference: str
    kind: str  # added | removed | changed
    details: list[str] = field(default_factory=list)


@dataclass
class Comparison:
    file_name: str
    project_id: str | None
    status: str  # error | new_project | identical | different
    message: str = ""
    budget_before: int | None = None
    budget_after: int | None = None
    retained_before: int | None = None
    retained_after: int | None = None
    changes: list[RowChange] = field(default_factory=list)


def compare_with_active(conn: Connection, path: Path) -> Comparison:
    item = load_file(path)
    if item.error is not None:
        return Comparison(path.name, None, "error", f"{item.error.code}: {item.error.message}")
    project_id = item.project_id
    active = conn.execute(
        select(db.project.c.active_file_id, db.source_file.c.sha256)
        .join(db.source_file, db.source_file.c.id == db.project.c.active_file_id)
        .where(db.project.c.project_id == project_id)
    ).first()
    if active is None:
        return Comparison(path.name, project_id, "new_project", "no active version yet")
    if active.sha256 == item.sha256:
        return Comparison(path.name, project_id, "identical", "same bytes as the active version")

    current = next(p for p in load_project_financials(conn) if p.project_id == project_id)
    new_rows = _checked_rows(item)
    result = Comparison(
        path.name,
        project_id,
        "different",
        budget_before=current.budget_cents,
        budget_after=item.project["approved_budget_cents"],
        retained_before=current.retained_cents,
        retained_after=sum(
            r["amount_cents"] or 0
            for r in new_rows.values()
            if r["decision"] == Decision.ACCEPTED.value
        ),
    )
    result.changes = _row_changes(_stored_rows(conn, active.active_file_id), new_rows)
    return result


def _checked_rows(item: LoadedFile) -> dict[str, dict]:
    lines = item.budget_lines  # already validated by load_file; None = no Budget sheet
    keys = None if lines is None else frozenset(comparison_key(x["line_code"]) for x in lines)
    context = ProjectContext(
        item.project_id,
        item.project["currency"],
        item.project["start_date"],
        item.project["end_date"],
        keys,
    )
    rows: dict[str, dict] = {}
    for row in check_rows(item.parsed.expense_rows, context):
        if row.decision is Decision.EMPTY:
            continue
        rows.setdefault(
            _key(row.reference, row.source.row_number),
            {
                "expense_date": row.expense_date,
                "supplier": row.supplier or None,
                "category": row.category or None,
                "amount_cents": row.amount_cents,
                "currency": row.currency or None,
                "document_ref": row.document_ref or None,
                "decision": row.decision.value,
                "reference": row.reference,
            },
        )
    return rows


def _stored_rows(conn: Connection, file_id: int) -> dict[str, dict]:
    r = db.expense_row.c
    rows: dict[str, dict] = {}
    query = (
        select(db.expense_row)
        .where(r.file_id == file_id, r.decision != Decision.EMPTY.value)
        .order_by(r.row_number)
    )
    for row in conn.execute(query):
        rows.setdefault(
            _key(row.reference or "", row.row_number),
            {
                "expense_date": row.expense_date,
                "supplier": row.supplier,
                "category": row.category,
                "amount_cents": row.amount_cents,
                "currency": row.currency,
                "document_ref": row.document_ref,
                "decision": row.decision,
                "reference": row.reference or "",
            },
        )
    return rows


def _key(reference: str, row_number: int) -> str:
    """Rows without reference cannot be matched: each one gets its own key."""
    return comparison_key(reference) or f"(no reference, row {row_number})"


def _row_changes(before: dict[str, dict], after: dict[str, dict]) -> list[RowChange]:
    changes = []
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key), after.get(key)
        if old is None:
            changes.append(RowChange(new["reference"] or key, "added"))
        elif new is None:
            changes.append(RowChange(old["reference"] or key, "removed"))
        else:
            details = [
                f"{name}: {old[name]!s} -> {new[name]!s}"
                for name in COMPARED_FIELDS
                if old[name] != new[name]
            ]
            if details:
                changes.append(RowChange(new["reference"] or key, "changed", details))
    return changes
