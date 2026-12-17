"""Human review of pending rows: traced, reversible by a later review, never silent."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from aurum import db
from aurum.finance import load_project_financials
from aurum.generator import ExpenseSpec, reference_portfolio, write_project_workbook
from aurum.importer import ReplacementRequest, import_paths
from aurum.provenance import check_report_against_files, trace_row
from aurum.review import ReviewDecision, ReviewError, review_row

A = "AGR-SN-001"
ACCEPT, REJECT = ReviewDecision.ACCEPT, ReviewDecision.REJECT


def expense(reference, document_ref="DOC", amount=Decimal("100.00")):
    return ExpenseSpec(
        reference, date(2026, 3, 1), "Demo supplier", "Training", amount, "EUR", document_ref
    )


@pytest.fixture
def pending_db(tmp_path, engine):
    """Project A with one accepted row (100) and one pending row (250, no document)."""
    project, _ = reference_portfolio()[0]
    rows = [
        expense("EXP-1"),
        expense("EXP-2", document_ref=None, amount=Decimal("250.00")),
        expense("EXP-3", amount="N/A"),
    ]
    import_paths(engine, [write_project_workbook(tmp_path / "a.xlsx", project, rows)], "test")
    return engine


def row_id(engine, reference) -> int:
    with engine.connect() as conn:
        return conn.execute(
            select(db.expense_row.c.id).where(db.expense_row.c.reference == reference)
        ).scalar()


def retained(engine) -> int:
    with engine.connect() as conn:
        [project] = load_project_financials(conn)
    return project.retained_cents


def test_accepting_a_pending_row_adds_it_to_the_totals(pending_db):
    assert retained(pending_db) == 10_000
    review_row(pending_db, row_id(pending_db, "EXP-2"), ACCEPT, "document received", "alice")
    assert retained(pending_db) == 35_000
    with pending_db.connect() as conn:
        assert all(check.ok for check in check_report_against_files(conn))


def test_latest_review_wins_and_every_review_is_kept(pending_db):
    target = row_id(pending_db, "EXP-2")
    review_row(pending_db, target, ACCEPT, "document received", "alice")
    review_row(pending_db, target, REJECT, "document is for another project", "bob")
    assert retained(pending_db) == 10_000
    with pending_db.connect() as conn:
        [trace] = trace_row(conn, target)
    assert (trace.import_decision, trace.decision) == ("pending", "rejected")
    assert [(r[0], r[2]) for r in trace.reviews] == [("accepted", "alice"), ("rejected", "bob")]


@pytest.mark.parametrize("reference", ["EXP-1", "EXP-3"])
def test_only_pending_rows_can_be_reviewed(pending_db, reference):
    with pytest.raises(ReviewError, match="only pending rows"):
        review_row(pending_db, row_id(pending_db, reference), ACCEPT, "why not", "alice")


def test_a_review_needs_a_reason_and_an_existing_row(pending_db):
    with pytest.raises(ReviewError, match="reason"):
        review_row(pending_db, row_id(pending_db, "EXP-2"), ACCEPT, "  ", "alice")
    with pytest.raises(ReviewError, match="no expense row"):
        review_row(pending_db, 999_999, ACCEPT, "reason", "alice")


def test_rows_of_a_replaced_version_cannot_be_reviewed(pending_db, tmp_path):
    old_row = row_id(pending_db, "EXP-2")
    project, _ = reference_portfolio()[0]
    v2 = write_project_workbook(tmp_path / "v2.xlsx", replace(project), [expense("EXP-1")])
    import_paths(pending_db, [v2], "test", replacement=ReplacementRequest("v2"))
    with pytest.raises(ReviewError, match="not active"):
        review_row(pending_db, old_row, ACCEPT, "too late", "alice")
    assert retained(pending_db) == 10_000
    assert A in {p.project_id for p in [*_projects(pending_db)]}


def _projects(engine):
    with engine.connect() as conn:
        return load_project_financials(conn)
