"""Findings of the milestone 2 adversarial review, each turned into a test."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest
from openpyxl import load_workbook
from sqlalchemy import select

from aurum import db, finance
from aurum.compare import compare_with_active
from aurum.exceptions import list_documents_charged_twice, list_line_overruns
from aurum.finance import UNALLOCATED, load_budget_line_usage, load_project_financials
from aurum.importer import import_paths, load_file
from aurum.portfolio_generator import (
    LAYOUTS,
    SCALE_SEED,
    ProjectPlan,
    Row,
    generate_portfolio,
    write_plan,
)
from aurum.provenance import check_report_against_files
from aurum.review import ReviewDecision, ReviewError, review_row
from aurum.rules import RULE_GUIDANCE
from aurum.service import exception_report

START, END = date(2026, 1, 1), date(2026, 12, 31)


def plan(
    rows: list[Row],
    lines=(("L1", "Line one", 60_000), ("L2", "Line two", 40_000)),
    layout=LAYOUTS[0],
    project_id="AGR-T-001",
) -> ProjectPlan:
    return ProjectPlan(
        project_id,
        "Test project",
        "Demo donor",
        "Demo programme",
        "Kenya",
        "Sustainable agriculture",
        START,
        END,
        list(lines),
        layout,
        rows,
    )


def row(ref, amount="100.00", **changes) -> Row:
    values = {
        "reference": ref,
        "date": date(2026, 3, 1),
        "supplier": "ACME",
        "category": "L1",
        "amount": Decimal(amount),
        "currency": "EUR",
        "document_ref": f"DOC-{ref}",
        "comment": None,
    }
    values.update(changes)
    return Row(values, "accepted")


def import_plan(engine, tmp_path, the_plan, name="p.xlsx"):
    path = write_plan(tmp_path / name, the_plan, overwrite=True)
    return import_paths(engine, [path], operator="test"), path


def row_id(engine, reference) -> int:
    with engine.connect() as conn:
        return conn.execute(
            select(db.expense_row.c.id).where(db.expense_row.c.reference == reference)
        ).scalar()


def retained(engine) -> int:
    with engine.connect() as conn:
        return sum(p.retained_cents for p in load_project_financials(conn))


# --- finance ---------------------------------------------------------------------------------


def test_a_foreign_currency_row_can_never_be_accepted_into_totals(tmp_path, engine):
    import_plan(engine, tmp_path, plan([row("R1"), row("R2", "500.00", currency="USD")]))
    with pytest.raises(ReviewError, match="never added"):
        review_row(engine, row_id(engine, "R2"), ReviewDecision.ACCEPT, "looks fine", "alice")
    with engine.begin() as conn:  # even a review written behind AURUM's back is not counted
        conn.execute(
            db.row_review.insert().values(
                expense_row_id=row_id(engine, "R2"),
                decision="accepted",
                reason="direct write",
                operator="intruder",
                reviewed_at="2026-12-17T00:00:00+00:00",
            )
        )
    assert retained(engine) == 10_000
    with engine.connect() as conn:
        [check] = check_report_against_files(conn)
    assert check.foreign_currency_rows == 1 and not check.ok


def test_cross_check_detects_a_bug_in_the_report_query(tmp_path, engine, monkeypatch):
    import_plan(engine, tmp_path, plan([row("R1"), row("R2", document_ref=None)]))
    review_row(engine, row_id(engine, "R2"), ReviewDecision.ACCEPT, "document seen", "alice")
    original = finance.effective_rows

    def ignoring_reviews():
        rows = original()
        return finance.select(
            *[c for c in rows.c if c.name not in ("decision", "counted")],
            rows.c.import_decision.label("decision"),
            finance.case((rows.c.import_decision == "accepted", 1), else_=0).label("counted"),
        ).subquery()

    monkeypatch.setattr(finance, "effective_rows", ignoring_reviews)
    with engine.connect() as conn:
        [check] = check_report_against_files(conn)
    assert (check.report_cents, check.file_cents, check.ok) == (10_000, 20_000, False)


def test_budget_lines_always_add_up_to_retained(tmp_path, engine):
    import_plan(engine, tmp_path, plan([row("R1"), row("R2", category="OTHER")]))
    review_row(engine, row_id(engine, "R2"), ReviewDecision.ACCEPT, "agreed with donor", "a")
    with engine.connect() as conn:
        usage = load_budget_line_usage(conn, "AGR-T-001")
    assert [u.line_code for u in usage] == ["L1", "L2", UNALLOCATED]
    assert sum(u.retained_cents for u in usage) == retained(engine) == 20_000


def test_same_invoice_twice_in_one_project_is_reported(tmp_path, engine):
    import_plan(
        engine,
        tmp_path,
        plan([row("R1", document_ref="INV-9"), row("R2", document_ref="INV-9", category="L2")]),
    )
    with engine.connect() as conn:
        [shared] = list_documents_charged_twice(conn)
    assert [p for p, _, _ in shared.occurrences] == ["AGR-T-001", "AGR-T-001"]


@pytest.mark.parametrize("placeholder", ["N/A", "-", "tbc", "Néant"])
def test_placeholder_document_is_a_missing_document(tmp_path, engine, placeholder):
    import_plan(engine, tmp_path, plan([row("R1", document_ref=placeholder)]))
    with engine.connect() as conn:
        issue = conn.execute(select(db.row_issue)).one()
    assert issue.rule_code == "DOCUMENT_MISSING" and retained(engine) == 0


def test_budget_line_overruns_are_listed(tmp_path, engine):
    import_plan(engine, tmp_path, plan([row("R1", "700.00")]))
    with engine.connect() as conn:
        [over] = list_line_overruns(conn)
    assert (over.line_code, over.overrun_cents) == ("L1", 10_000)


# --- import and layouts ----------------------------------------------------------------------


def test_totals_rows_are_recognised_in_expenses_and_budget(tmp_path, engine):
    the_plan = plan(
        [row("R1"), Row({"reference": "Total", "amount": Decimal("100.00")}, "rejected")]
    )
    path = write_plan(tmp_path / "t.xlsx", the_plan)
    book = load_workbook(path)
    book["Budget"].append(["TOTAL", "", Decimal("1000.00")])
    book.save(path)
    import_paths(engine, [path], operator="test")
    with engine.connect() as conn:
        codes = {i.rule_code for i in conn.execute(select(db.row_issue))}
    assert codes == {"TOTAL_ROW"} and retained(engine) == 10_000


def test_wrong_budget_total_row_is_explained(tmp_path):
    path = write_plan(tmp_path / "t.xlsx", plan([row("R1")]))
    book = load_workbook(path)
    book["Budget"].append(["Total", "", Decimal("999.00")])
    book.save(path)
    item = load_file(path)
    assert item.error.code == "BUDGET_LINES_MISMATCH" and "totals row" in item.error.message


def test_unread_sheets_are_named_in_the_import_message(tmp_path, engine):
    path = write_plan(tmp_path / "t.xlsx", plan([row("R1")]))
    book = load_workbook(path)
    book.create_sheet("Budget 2026 draft")
    book.save(path)
    [result] = import_paths(engine, [path], operator="test").files
    assert "sheets not read: Budget 2026 draft" in result.message


def test_nine_title_rows_are_accepted_ten_are_not(tmp_path):
    for titles, ok in ((9, True), (10, False)):
        layout = replace(LAYOUTS[0], title_rows=tuple(f"title {n}" for n in range(titles)))
        item = load_file(write_plan(tmp_path / f"{titles}.xlsx", plan([row("R1")], layout=layout)))
        assert (item.error is None) is ok


@pytest.mark.parametrize(
    ("change", "decision"),
    [
        ({"date": END}, "accepted"),
        ({"date": END + timedelta(days=1)}, "pending"),
        ({"date": START}, "accepted"),
        ({"date": START - timedelta(days=1)}, "pending"),
        ({"amount": Decimal("0.01")}, "accepted"),
        ({"amount": Decimal("0.00")}, "rejected"),
    ],
)
def test_rule_boundaries(tmp_path, engine, change, decision):
    import_plan(
        engine,
        tmp_path,
        plan(
            [
                row(
                    "R1",
                    **{k: v for k, v in change.items() if k != "amount"},
                    **({"amount": change["amount"]} if "amount" in change else {}),
                )
            ]
        ),
    )
    with engine.connect() as conn:
        assert conn.execute(select(db.expense_row.c.decision)).scalar() == decision


# --- compare ---------------------------------------------------------------------------------


def test_compare_shows_every_occurrence_budget_lines_and_dropped_reviews(tmp_path, engine):
    old = plan([row("R1"), row("R2", document_ref=None), row("R3"), row("R3", "50.00")])
    import_plan(engine, tmp_path, old)
    review_row(engine, row_id(engine, "R2"), ReviewDecision.ACCEPT, "doc seen", "alice")
    new = plan(
        [row("R1"), row("R2", document_ref=None), row("R3"), row("R3", "75.00"), row("", "20.00")],
        lines=(("L1", "Line one", 50_000), ("L3", "New", 50_000)),
    )
    path = write_plan(tmp_path / "v2.xlsx", new)
    with engine.connect() as conn:
        result = compare_with_active(conn, path)
    kinds = {(c.reference, c.kind) for c in result.changes}
    assert ("R3 (occurrence 2)", "changed") in kinds
    assert any(kind == "added" and "without reference" in ref for ref, kind in kinds)
    assert result.reviews_dropped == 1
    assert any("L3 added" in c for c in result.budget_line_changes)
    # only R1 counts: R2 is pending again (reviews do not carry over), the two R3 rows
    # reuse one reference with different values (both pending), the row without
    # reference is rejected
    assert result.retained_after == 10_000


# --- review trail, exceptions wording, scale set -----------------------------------------------


def test_review_reason_and_operator_are_stored_and_must_be_visible(tmp_path, engine):
    import_plan(engine, tmp_path, plan([row("R1", document_ref=None), row("R1")]))
    target = row_id(engine, "R1")
    with pytest.raises(ReviewError, match="readable reason"):
        review_row(engine, target, ReviewDecision.ACCEPT, "​‮ \x1b", "alice")
    with pytest.raises(ReviewError, match="operator"):
        review_row(engine, target, ReviewDecision.ACCEPT, "fine", "​")


def test_duplicate_rows_cannot_be_reviewed(tmp_path, engine):
    import_plan(engine, tmp_path, plan([row("R1"), row("R1")]))
    with engine.connect() as conn:
        duplicate = conn.execute(
            select(db.expense_row.c.id).where(db.expense_row.c.decision == "duplicate")
        ).scalar()
    with pytest.raises(ReviewError, match="only pending rows"):
        review_row(engine, duplicate, ReviewDecision.ACCEPT, "it is real", "alice")


def test_exception_entries_carry_rule_effect_and_action(tmp_path, engine):
    import_plan(engine, tmp_path, plan([row("R1", currency="USD")]))
    with engine.connect() as conn:
        [item] = exception_report(conn).row_issues
    assert (item.rule_code, item.observed) == ("CURRENCY_MISMATCH", "USD")
    assert (item.effect_on_totals, item.proposed_action) == RULE_GUIDANCE["CURRENCY_MISMATCH"]
    assert item.excel_location.endswith("Expenses!row 2")


def test_scale_set_matches_its_manifest(tmp_path, engine):
    manifest = generate_portfolio(tmp_path / "scale", count=40, seed=SCALE_SEED, with_updates=False)
    import_paths(engine, [tmp_path / "scale"], operator="test")
    with engine.connect() as conn:
        actual = {
            p.project_id: (p.budget_cents, p.retained_cents) for p in load_project_financials(conn)
        }
    assert actual == {p.project_id: (p.budget_cents, p.retained_cents) for p in manifest.projects}
