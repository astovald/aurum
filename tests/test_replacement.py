"""A modified workbook must never be added silently on top of the previous version."""

from dataclasses import replace
from decimal import Decimal

import pytest
from sqlalchemy import select

from aurum import db
from aurum.finance import load_project_financials
from aurum.generator import (
    REFERENCE_FILE_NAMES,
    ExpenseSpec,
    reference_portfolio,
    write_project_workbook,
)
from aurum.importer import ReplacementRequest, import_paths

A = "AGR-SN-001"


@pytest.fixture
def modified_a(tmp_path):
    """Project A, new version: one more valid expense of 1,000 EUR."""
    project, expenses = reference_portfolio()[0]
    extra = replace(
        expenses[1], reference="EXP-A-003", amount=Decimal("1000.00"), document_ref="DOC-A-003"
    )
    path = tmp_path / "v2" / REFERENCE_FILE_NAMES[A]
    return write_project_workbook(path, project, [*expenses, extra])


def retained_a(engine) -> int:
    with engine.connect() as conn:
        return next(p for p in load_project_financials(conn) if p.project_id == A).retained_cents


def test_changed_version_is_a_conflict_and_changes_nothing(imported, modified_a):
    result = import_paths(imported, [modified_a], operator="test")
    [file_result] = result.files
    assert file_result.outcome == "conflict"
    assert retained_a(imported) == 750_000


def test_controlled_replacement_switches_version_and_is_logged(imported, modified_a):
    request = ReplacementRequest("corrected workbook received from partner")
    [file_result] = import_paths(
        imported, [modified_a], operator="alice", replacement=request
    ).files
    assert file_result.outcome == "replacement"
    assert retained_a(imported) == 850_000  # 7,500 + 1,000, the old rows no longer count
    with imported.connect() as conn:
        log = conn.execute(select(db.replacement)).one()
        old_rows = conn.execute(
            select(db.expense_row).where(db.expense_row.c.file_id == log.previous_file_id)
        ).all()
    assert (log.project_id, log.operator) == (A, "alice")
    assert log.reason == "corrected workbook received from partner"
    assert len(old_rows) == 3  # history kept, not deleted


def test_replacement_requires_a_reason():
    with pytest.raises(ValueError):
        ReplacementRequest("   ")


def test_reimporting_after_replacement_is_stable(imported, modified_a):
    request = ReplacementRequest("v2")
    import_paths(imported, [modified_a], operator="test", replacement=request)
    [again] = import_paths(imported, [modified_a], operator="test").files
    assert again.outcome == "unchanged"
    assert retained_a(imported) == 850_000


def test_comma_decimal_text_is_rejected_and_kept_raw(tmp_path, engine):
    project, _ = reference_portfolio()[0]
    odd = ExpenseSpec("EXP-X", "2026-05-01", "Demo", "Misc", "12,50", "EUR", "DOC-X")
    path = write_project_workbook(tmp_path / "odd.xlsx", project, [odd])
    import_paths(engine, [path], operator="test")
    with engine.connect() as conn:
        stored = conn.execute(select(db.expense_row)).one()
    assert stored.decision == "rejected"
    assert '"12,50"' in stored.raw_json
