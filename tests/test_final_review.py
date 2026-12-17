"""Findings of the final adversarial review (milestones 3 to 5), each turned into a test."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select
from streamlit.testing.v1 import AppTest

from aurum import db, service
from aurum.dashboard.app import safe_upload_name
from aurum.dashboard.ask_page import ANSWER_KEY, FIGURES_TITLE, TOGGLE_KEY
from aurum.exceptions import list_documents_charged_twice
from aurum.exports import export_csv
from aurum.generator import generate_reference_workbooks
from aurum.importer import import_paths
from aurum.portfolio_generator import LAYOUTS, ProjectPlan, Row, generate_portfolio, write_plan
from aurum.scope import Scope

APP = str(Path(__file__).resolve().parents[1] / "src" / "aurum" / "dashboard" / "app.py")


def row(ref, **changes) -> Row:
    values = {
        "reference": ref,
        "date": date(2026, 3, 1),
        "supplier": "ACME",
        "category": "L1",
        "amount": Decimal("100.00"),
        "currency": "EUR",
        "document_ref": f"DOC-{ref}",
        "comment": None,
    }
    values.update(changes)
    return Row(values, "accepted")


def plan(project_id: str, rows: list[Row]) -> ProjectPlan:
    return ProjectPlan(
        project_id,
        "Test",
        "Donor",
        "Programme",
        "Kenya",
        "Sustainable agriculture",
        date(2026, 1, 1),
        date(2027, 12, 31),
        [("L1", "Line", 100_000)],
        LAYOUTS[0],
        rows,
    )


# --- consistency between views -------------------------------------------------------------


def test_undated_rows_follow_one_rule_in_every_list(tmp_path, engine):
    path = write_plan(
        tmp_path / "p.xlsx",
        plan(
            "AGR-T-001",
            [
                row("R1"),
                row("R2", date="not a date"),
                row("R3", date=date(2027, 3, 1), document_ref=None),
            ],
        ),
    )
    import_paths(engine, [path], operator="test")
    scope = Scope(period_start=date(2027, 1, 1), period_end=date(2027, 12, 31))
    with engine.connect() as conn:
        exceptions = {e.row_id for e in service.exception_report(conn, scope).row_issues}
        listed = {e.row_id for e in service.expenses(conn, scope)}
        excluded = service.portfolio(conn, scope).rows_not_in_totals
        exported = export_csv(conn, "expenses", scope)
    assert exceptions <= listed  # every exception can be drilled down from the list
    assert excluded == {"rejected": 1, "pending": 1}
    assert exported.count("\n") == 1 + len(listed)


def test_documents_counted_twice_survive_a_project_filter(tmp_path, engine):
    shared = {"supplier": "ACME", "document_ref": "INV-9", "amount": Decimal("100.00")}
    import_paths(
        engine,
        [
            write_plan(tmp_path / "a.xlsx", plan("AGR-T-001", [row("A", **shared)])),
            write_plan(tmp_path / "b.xlsx", plan("AGR-T-002", [row("B", **shared)])),
        ],
        operator="test",
    )
    with engine.connect() as conn:
        assert len(list_documents_charged_twice(conn, Scope(project_id="AGR-T-001"))) == 1
        assert len(list_documents_charged_twice(conn, Scope(country="Peru"))) == 0


def test_issue_count_counts_rows_not_issues(tmp_path, engine):
    path = write_plan(
        tmp_path / "p.xlsx", plan("AGR-T-001", [row("R1", document_ref=None, supplier=None)])
    )  # one row, two issues
    import_paths(engine, [path], operator="test")
    with engine.connect() as conn:
        assert service.project_detail(conn, "AGR-T-001").issue_count == 1


# --- dashboard --------------------------------------------------------------------------------


@pytest.fixture
def small_db(tmp_path, monkeypatch):
    generate_reference_workbooks(tmp_path / "ref")
    path = tmp_path / "dash.sqlite"
    engine = db.create_db_engine(path)
    import_paths(engine, [tmp_path / "ref"], operator="test")
    monkeypatch.setenv("AURUM_DB_PATH", str(path))
    yield tmp_path, engine
    engine.dispose()


def open_app() -> AppTest:
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state[TOGGLE_KEY] = False
    return at.run()


def test_ask_answer_is_withdrawn_after_new_data(small_db):
    root, engine = small_db
    at = open_app()
    at = at.sidebar.radio(key="page").set_value("Ask Aurum").run()
    at = at.chat_input[0].set_value("What is the portfolio total?").run()
    assert any(s.value == FIGURES_TITLE for s in at.subheader)
    generate_portfolio(root / "more", count=1, with_updates=False)
    import_paths(engine, [root / "more"], operator="test")
    at = at.run()
    assert ANSWER_KEY not in at.session_state
    assert not any(s.value == FIGURES_TITLE for s in at.subheader)
    assert any("changed since the last answer" in i.value for i in at.info)


def test_dashboard_folder_import_records_the_batch(small_db):
    root, engine = small_db
    generate_portfolio(root / "folder", count=2, with_updates=False)
    at = open_app()
    at = at.sidebar.radio(key="page").set_value("Import history").run()
    at.text_input(key="import_folder").set_value(str(root / "folder"))
    at = next(b for b in at.button if b.label == "Import").click().run()
    assert not at.exception
    with engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(db.project)).scalar() == 5


def test_dashboard_refuses_a_missing_database(tmp_path, monkeypatch):
    missing = tmp_path / "nope.sqlite"
    monkeypatch.setenv("AURUM_DB_PATH", str(missing))
    at = open_app()
    assert any("No database at" in e.value for e in at.error) and not missing.exists()


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("../../evil.xlsx", "evil.xlsx"),
        ("C:\\temp\\a.xlsx", "a.xlsx"),
        ("report.xlsx:hidden", "report.xlsx_hidden"),
        ("CON.xlsx", None),
        ("nul", None),
        ("   ", None),
        ("Budget été.xlsx", "Budget _t_.xlsx"),
    ],
)
def test_upload_names_are_made_safe(name, expected):
    assert safe_upload_name(name) == expected


def test_dashboard_tables_neutralise_formulas(tmp_path, monkeypatch):
    # openpyxl stores text starting with "=" as a formula, so the payloads start with
    # "@" and "+", which a spreadsheet would also execute when re-opening a CSV.
    path = write_plan(
        tmp_path / "p.xlsx",
        plan(
            "AGR-T-001",
            [
                row("R1", supplier="@SUM(1+1)*cmd|' /C calc'!A0"),
                row("R2", supplier="+HYPERLINK(1)"),
            ],
        ),
    )
    db_path = tmp_path / "f.sqlite"
    engine = db.create_db_engine(db_path)
    import_paths(engine, [path], operator="test")
    engine.dispose()
    monkeypatch.setenv("AURUM_DB_PATH", str(db_path))
    at = open_app()
    at = at.sidebar.radio(key="page").set_value("Projects").run()
    cells = [str(v) for frame in at.dataframe for v in frame.value.to_numpy().ravel()]
    assert "'@SUM(1+1)*cmd|' /C calc'!A0" in cells and "'+HYPERLINK(1)" in cells
    assert not any(c.startswith(("=", "+", "@")) for c in cells)


def test_indicator_dictionary_doc_matches_the_code_word_for_word():
    from aurum.indicators import INDICATORS

    doc = (Path(__file__).resolve().parents[1] / "docs" / "INDICATORS.md").read_text(
        encoding="utf-8"
    )
    for indicator in INDICATORS:
        assert indicator.formula in doc, indicator.name
        assert indicator.definition in doc, indicator.name
