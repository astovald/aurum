"""End-to-end check of the milestone 1 reference case: Excel -> SQLite -> figures -> source."""

import hashlib
from decimal import Decimal

from sqlalchemy import func, select

from aurum import db
from aurum.finance import count_excluded_rows, load_project_financials, summarize_portfolio
from aurum.importer import import_paths
from aurum.provenance import reconcile_files, trace_expense

A, B, C = "AGR-SN-001", "AGR-KE-002", "ENE-PE-003"


def figures(engine):
    with engine.connect() as conn:
        projects = {p.project_id: p for p in load_project_financials(conn)}
        [eur] = summarize_portfolio(list(projects.values()))
    return projects, eur


def row_count(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(db.expense_row)).scalar()


def test_project_figures_match_the_reference_case(imported):
    projects, _ = figures(imported)
    a, b, c = projects[A], projects[B], projects[C]
    assert (a.budget_cents, a.retained_cents, a.balance_cents) == (1_000_000, 750_000, 250_000)
    assert a.utilization == Decimal("75.00")
    assert (b.budget_cents, b.retained_cents, b.overrun_cents) == (500_000, 550_000, 50_000)
    assert (c.budget_cents, c.retained_cents, c.utilization) == (0, 0, None)


def test_portfolio_totals_match_the_reference_case(imported):
    _, eur = figures(imported)
    assert eur.budget_cents == 1_500_000
    assert eur.retained_cents == 1_300_000
    assert eur.balance_cents == 200_000
    assert eur.utilization == Decimal("86.67")


def test_duplicate_and_invalid_rows_are_stored_but_not_counted(imported):
    with imported.connect() as conn:
        assert count_excluded_rows(conn) == {"duplicate": 1, "rejected": 1}
        recon = {r.project_id: r for r in reconcile_files(conn)}
    assert (recon[A].rows_in_sheet, recon[A].accepted, recon[A].duplicate) == (3, 2, 1)
    assert (recon[B].rows_in_sheet, recon[B].accepted, recon[B].rejected) == (3, 2, 1)
    assert all(r.check == "OK" for r in recon.values())


def test_second_import_changes_no_total_and_adds_no_row(imported, reference_dir):
    rows_before = row_count(imported)
    result = import_paths(imported, [reference_dir], operator="test")
    assert {f.outcome for f in result.files} == {"unchanged"}
    assert row_count(imported) == rows_before
    _, eur = figures(imported)
    assert (eur.budget_cents, eur.retained_cents, eur.utilization) == (
        1_500_000,
        1_300_000,
        Decimal("86.67"),
    )


def test_an_expense_can_be_traced_back_to_its_excel_row(imported, reference_dir):
    with imported.connect() as conn:
        [trace] = trace_expense(conn, A, "EXP-A-002")
    source = reference_dir / "AGR-SN-001_agroecology_seed_network.xlsx"
    assert trace.counted_in_totals
    assert trace.amount_cents == 350_000
    assert trace.file_name == source.name
    assert trace.sha256 == hashlib.sha256(source.read_bytes()).hexdigest()
    assert (trace.sheet_name, trace.row_number) == ("Expenses", 3)
    raw = {cell["header"]: cell["value"] for cell in trace.raw_cells}
    assert raw["reference"] == "EXP-A-002" and raw["amount"] == 3500
    assert [cell["column"] for cell in trace.raw_cells] == list("ABCDEFG")


def test_duplicate_row_trace_explains_why_it_is_excluded(imported):
    with imported.connect() as conn:
        original, duplicate = trace_expense(conn, A, "EXP-A-001")
    assert (original.row_number, original.counted_in_totals) == (2, True)
    assert (duplicate.row_number, duplicate.decision, duplicate.counted_in_totals) == (
        4,
        "duplicate",
        False,
    )
    assert duplicate.issues[0][0] == "DUPLICATE_EXACT"


def test_budget_is_traced_to_its_cell(imported):
    with imported.connect() as conn:
        cell = conn.execute(
            select(db.project_version.c.budget_cell).where(db.project_version.c.project_id == A)
        ).scalar()
    assert cell == "Project!B10"


def test_source_workbooks_are_never_modified(engine, reference_dir):
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in reference_dir.iterdir()}
    import_paths(engine, [reference_dir], operator="test")
    import_paths(engine, [reference_dir], operator="test")
    after = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in reference_dir.iterdir()}
    assert after == before
