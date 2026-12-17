"""Findings of the milestone 1 adversarial review, each turned into a test."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

from openpyxl import load_workbook
from sqlalchemy import delete, func, select

from aurum import db, importer
from aurum.finance import load_project_financials
from aurum.generator import ExpenseSpec, reference_portfolio, write_project_workbook
from aurum.importer import ReplacementRequest, import_paths
from aurum.provenance import check_report_against_files, reconcile_files

A = "AGR-SN-001"


def project_a():
    return reference_portfolio()[0]


def write_a(path, expenses=None, **project_changes):
    project, default_expenses = project_a()
    rows = default_expenses if expenses is None else expenses
    return write_project_workbook(path, replace(project, **project_changes), rows)


def expense(reference="EXP-1", amount=Decimal("100.00"), **changes) -> ExpenseSpec:
    values = dict(
        reference=reference,
        date=date(2026, 3, 1),
        supplier="Demo supplier",
        category="Training",
        amount=amount,
        currency="EUR",
        document_ref="DOC-1",
    )
    return ExpenseSpec(**{**values, **changes})


def retained(engine) -> dict[str, int]:
    with engine.connect() as conn:
        return {p.project_id: p.retained_cents for p in load_project_financials(conn)}


def budgets(engine) -> dict[str, int]:
    with engine.connect() as conn:
        return {p.project_id: p.budget_cents for p in load_project_financials(conn)}


# --- one bad file never stops the batch ---------------------------------------------------


def test_oversized_amount_rejects_the_row_and_the_batch_goes_on(tmp_path, engine):
    folder = tmp_path / "batch"
    write_a(folder / "a.xlsx", [expense(amount=1e30), expense("EXP-2")])
    write_a(folder / "b.xlsx", project_id="AGR-XX-009")
    result = import_paths(engine, [folder], operator="test")
    assert [f.outcome for f in result.files] == ["imported", "imported"]
    assert retained(engine) == {A: 10_000, "AGR-XX-009": 750_000}


def test_unexpected_error_is_recorded_and_other_files_are_imported(tmp_path, engine, monkeypatch):
    folder = tmp_path / "batch"
    write_a(folder / "a_broken.xlsx")
    write_a(folder / "b_ok.xlsx", project_id="AGR-XX-009")
    real_store = importer._store_version

    def store_or_fail(conn, file_id, item):
        if item.path.name == "a_broken.xlsx":
            raise RuntimeError("simulated crash")
        real_store(conn, file_id, item)

    monkeypatch.setattr(importer, "_store_version", store_or_fail)
    result = import_paths(engine, [folder], operator="test")
    assert [(f.outcome, f.code) for f in result.files] == [
        ("rejected", "INTERNAL_ERROR"),
        ("imported", "FIRST_VERSION"),
    ]
    assert set(retained(engine)) == {"AGR-XX-009"}  # nothing half-stored for the broken file


def test_sub_folders_are_reported_as_skipped(tmp_path, engine):
    folder = tmp_path / "batch"
    write_a(folder / "a.xlsx")
    (folder / "archive").mkdir()
    result = import_paths(engine, [folder], operator="test")
    assert len(result.files) == 1 and "sub-folder" in result.skipped[0]


# --- versions: never ambiguous, never silent ------------------------------------------------


def test_two_versions_of_one_project_in_a_batch_change_nothing(imported, tmp_path):
    folder = tmp_path / "two_versions"
    write_a(folder / "a_corrected.xlsx", [*project_a()[1], expense("EXP-A-009")])
    write_a(folder / "b_original_again.xlsx")
    request = ReplacementRequest("corrected version")
    result = import_paths(imported, [folder], operator="test", replacement=request)
    assert {(f.outcome, f.code) for f in result.files} == {
        ("conflict", "SEVERAL_VERSIONS_IN_BATCH")
    }
    assert retained(imported)[A] == 750_000


def test_project_id_letter_case_does_not_create_a_second_project(imported, tmp_path):
    path = write_a(
        tmp_path / "lower.xlsx", [*project_a()[1], expense("EXP-A-009")], project_id="agr-sn-001"
    )
    [result] = import_paths(imported, [path], operator="test").files
    assert (result.project_id, result.outcome) == (A, "conflict")
    assert sum(budgets(imported).values()) == 1_500_000  # budget not counted twice


def test_replacement_keeps_the_previous_budget_in_history(imported, tmp_path):
    path = write_a(tmp_path / "v2.xlsx", approved_budget=Decimal("12000.00"))
    import_paths(imported, [path], operator="test", replacement=ReplacementRequest("new budget"))
    assert budgets(imported)[A] == 1_200_000
    with imported.connect() as conn:
        history = (
            conn.execute(
                select(db.project_version.c.approved_budget_cents)
                .where(db.project_version.c.project_id == A)
                .order_by(db.project_version.c.file_id)
            )
            .scalars()
            .all()
        )
    assert history == [1_000_000, 1_200_000]


def test_rollback_to_an_earlier_version_is_explicit(imported, reference_dir, tmp_path):
    v2 = write_a(tmp_path / "v2.xlsx", approved_budget=Decimal("12000.00"))
    import_paths(imported, [v2], operator="test", replacement=ReplacementRequest("v2"))
    v1 = reference_dir / "AGR-SN-001_agroecology_seed_network.xlsx"
    [back] = import_paths(
        imported, [v1], operator="test", replacement=ReplacementRequest("v2 was wrong")
    ).files
    assert back.outcome == "replacement" and "rollback" in back.message
    assert budgets(imported)[A] == 1_000_000


# --- rows: every Excel row, every value, one decision ---------------------------------------


def test_pending_rows_are_stored_but_never_counted(tmp_path, engine):
    rows = [
        expense("EXP-1"),
        expense("EXP-2", document_ref=None),
        expense("EXP-3", currency="USD"),
        expense("EXP-4", date=date(2030, 1, 1)),
    ]
    import_paths(engine, [write_a(tmp_path / "a.xlsx", rows)], operator="test")
    assert retained(engine)[A] == 10_000
    with engine.connect() as conn:
        [recon] = reconcile_files(conn)
    assert (recon.accepted, recon.pending, recon.check) == (1, 3, "OK")


def test_case_variant_of_a_row_is_detected_as_duplicate(tmp_path, engine):
    rows = [expense("EXP-1"), expense("exp-1", supplier="DEMO SUPPLIER")]
    import_paths(engine, [write_a(tmp_path / "a.xlsx", rows)], operator="test")
    assert retained(engine)[A] == 10_000


def _edit_expenses_sheet(path, edit):
    workbook = load_workbook(path)
    edit(workbook["Expenses"])
    workbook.save(path)


def test_merged_cells_hidden_rows_and_unlabelled_columns_are_handled(tmp_path, engine):
    path = write_a(tmp_path / "a.xlsx", [expense("EXP-1"), expense("EXP-2"), expense("EXP-3")])

    def edit(sheet):
        sheet.merge_cells("C3:D3")  # supplier and category merged on row 3
        sheet.row_dimensions[4].hidden = True
        sheet["I2"] = "note outside the table"  # value in a column without header

    _edit_expenses_sheet(path, edit)
    [result] = import_paths(engine, [path], operator="test").files
    assert result.outcome == "imported"
    with engine.connect() as conn:
        rows = {r.row_number: r for r in conn.execute(select(db.expense_row))}
        codes = {(i.rule_code) for i in conn.execute(select(db.row_issue))}
    assert '"note outside the table"' in rows[2].raw_json
    assert "ROW_HIDDEN" in codes and "CATEGORY_MISSING" in codes


def test_formula_without_calculated_value_is_explained(tmp_path, engine):
    path = write_a(tmp_path / "a.xlsx", [expense("EXP-1")])
    _edit_expenses_sheet(path, lambda sheet: sheet.__setitem__("E2", "=1000+500"))
    import_paths(engine, [path], operator="test")
    with engine.connect() as conn:
        row = conn.execute(select(db.expense_row)).one()
        issue = conn.execute(select(db.row_issue)).one()
    assert row.decision == "rejected" and '"formula": "=1000+500"' in row.raw_json
    assert issue.rule_code == "AMOUNT_INVALID" and "formula" in issue.message


# --- reconciliation can really fail ---------------------------------------------------------


def test_reconciliation_detects_a_lost_row(imported):
    with imported.begin() as conn:
        victim = conn.execute(
            select(func.max(db.expense_row.c.id)).where(db.expense_row.c.decision == "duplicate")
        ).scalar()
        conn.execute(delete(db.row_issue).where(db.row_issue.c.expense_row_id == victim))
        conn.execute(delete(db.expense_row).where(db.expense_row.c.id == victim))
    with imported.connect() as conn:
        checks = {r.project_id: r.check for r in reconcile_files(conn)}
    assert checks[A] == "MISMATCH"


def test_report_and_file_reconciliation_agree(imported):
    with imported.connect() as conn:
        assert all(check.ok for check in check_report_against_files(conn))
