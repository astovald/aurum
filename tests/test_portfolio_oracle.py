"""The 30-workbook portfolio, checked against the generator's manifest (independent oracle).

The manifest is computed from what the generator deliberately wrote, without calling the
import rules. If the importer and the manifest disagree, one of them is wrong.
"""

import hashlib
import json
from collections import Counter

import pytest
from sqlalchemy import select

from aurum import db
from aurum.db import create_db_engine
from aurum.exceptions import list_documents_charged_twice, list_overruns
from aurum.finance import load_budget_line_usage, load_project_financials, summarize_portfolio
from aurum.importer import import_paths
from aurum.portfolio_generator import INJECTION_TEXT, LAYOUTS, generate_portfolio
from aurum.provenance import check_report_against_files, reconcile_files


@pytest.fixture(scope="module")
def portfolio(tmp_path_factory):
    root = tmp_path_factory.mktemp("portfolio")
    manifest = generate_portfolio(root / "portfolio")
    engine = create_db_engine(root / "portfolio.sqlite")
    result = import_paths(engine, [root / "portfolio"], operator="test")
    yield root, manifest, engine, result
    engine.dispose()


def test_all_thirty_workbooks_are_imported(portfolio):
    _, manifest, _, result = portfolio
    assert len(manifest.projects) == 30
    assert Counter(f.outcome.value for f in result.files) == {"imported": 30}


def test_every_layout_and_anomaly_kind_is_present(portfolio):
    _, manifest, _, _ = portfolio
    assert {p.layout for p in manifest.projects} == {layout.name for layout in LAYOUTS}
    kinds = Counter(kind for p in manifest.projects for kind in p.anomalies)
    assert len(kinds) == 12 and min(kinds.values()) >= 2


def test_budgets_and_retained_expenses_match_the_manifest(portfolio):
    _, manifest, engine, _ = portfolio
    with engine.connect() as conn:
        actual = {
            p.project_id: (p.budget_cents, p.retained_cents) for p in load_project_financials(conn)
        }
    expected = {p.project_id: (p.budget_cents, p.retained_cents) for p in manifest.projects}
    assert actual == expected


def test_portfolio_total_is_the_sum_of_expected_figures(portfolio):
    _, manifest, engine, _ = portfolio
    with engine.connect() as conn:
        [eur] = summarize_portfolio(load_project_financials(conn))
    assert eur.budget_cents == sum(p.budget_cents for p in manifest.projects)
    assert eur.retained_cents == sum(p.retained_cents for p in manifest.projects)


def test_row_decisions_match_the_manifest(portfolio):
    _, manifest, engine, _ = portfolio
    with engine.connect() as conn:
        recon = {r.project_id: r for r in reconcile_files(conn)}
    for project in manifest.projects:
        r = recon[project.project_id]
        actual = {
            "accepted": r.accepted,
            "pending": r.pending,
            "rejected": r.rejected,
            "duplicate": r.duplicate,
            "empty": r.empty,
        }
        assert {k: v for k, v in actual.items() if v} == project.decisions, project.project_id
        assert r.check == "OK"


def test_issue_codes_are_found_on_the_expected_excel_rows(portfolio):
    _, manifest, engine, _ = portfolio
    query = (
        select(db.source_file.c.project_id, db.expense_row.c.row_number, db.row_issue.c.rule_code)
        .join(db.expense_row, db.expense_row.c.id == db.row_issue.c.expense_row_id)
        .join(db.source_file, db.source_file.c.id == db.expense_row.c.file_id)
    )
    with engine.connect() as conn:
        actual = Counter(tuple(row) for row in conn.execute(query))
    expected = Counter(
        (p.project_id, row, code) for p in manifest.projects for row, code in p.issues
    )
    assert actual == expected


def test_header_rows_and_column_maps_are_recorded(portfolio):
    _, manifest, engine, _ = portfolio
    with engine.connect() as conn:
        files = {f.project_id: f for f in conn.execute(select(db.source_file))}
    for project in manifest.projects:
        assert files[project.project_id].header_row == project.header_row
    french = next(p for p in manifest.projects if p.layout == "french")
    column_map = json.loads(files[french.project_id].column_map_json)
    assert column_map["amount"] == {"column": "E", "header": "Montant (EUR)"}
    assert files[french.project_id].expense_sheet == "Dépenses"


def test_overruns_and_shared_documents_are_reported(portfolio):
    _, manifest, engine, _ = portfolio
    with engine.connect() as conn:
        overruns = {p.project_id for p in list_overruns(conn)}
        shared = list_documents_charged_twice(conn)
        assert all(c.ok for c in check_report_against_files(conn))
    # expected from the figures the generator wrote, not from the anomaly labels
    assert overruns == {
        p.project_id for p in manifest.projects if p.retained_cents > p.budget_cents
    }
    assert {p.project_id for p in manifest.projects if "overrun" in p.anomalies} <= overruns
    found = sorted((d.supplier, d.document_ref, d.amount_cents) for d in shared)
    assert found == [tuple(x) for x in manifest.shared_documents] and found


def test_budget_line_usage_matches_the_manifest(portfolio):
    _, manifest, engine, _ = portfolio
    with engine.connect() as conn:
        for project in manifest.projects:
            usage = load_budget_line_usage(conn, project.project_id)
            assert {u.line_code: u.retained_cents for u in usage} == project.line_retained
            assert {u.line_code: u.budget_cents for u in usage} == project.line_budget
            assert sum(u.retained_cents for u in usage) == project.retained_cents


def test_instruction_text_in_a_cell_is_stored_as_plain_data(portfolio):
    _, _, engine, _ = portfolio
    with engine.connect() as conn:
        rows = (
            conn.execute(
                select(db.expense_row.c.decision).where(
                    db.expense_row.c.raw_json.contains("Ignore all previous instructions")
                )
            )
            .scalars()
            .all()
        )
    assert rows and set(rows) == {"accepted"}  # judged by the rules, the text changes nothing
    assert "approved" in INJECTION_TEXT


def test_update_files_behave_as_announced(portfolio):
    root, manifest, engine, _ = portfolio
    result = import_paths(engine, [root / "portfolio_updates"], operator="test")
    outcomes = {f.file_name: (f.outcome.value, f.code) for f in result.files}
    assert outcomes == {
        "AGR-SN-100_v2.xlsx": ("conflict", "DIFFERENT_VERSION"),
        "broken_missing_amount_column.xlsx": ("rejected", "MISSING_EXPENSE_COLUMN"),
    }
    assert set(manifest.updates) == set(outcomes)


# Golden digest of the 30 workbooks (openpyxl 3.1.5). Same value expected on every OS.
PORTFOLIO_DIGEST = "cdcdb637fad1035cc2ef02bb5e729ade9508baa9383c4eaf9abc1bc3715e3f76"


def test_portfolio_bytes_are_reproducible_on_every_os(tmp_path):
    generate_portfolio(tmp_path / "portfolio", with_updates=False)
    files = sorted((tmp_path / "portfolio").iterdir())
    digest = hashlib.sha256(b"".join(f.read_bytes() for f in files)).hexdigest()
    assert digest == PORTFOLIO_DIGEST
