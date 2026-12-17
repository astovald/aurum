"""Streamlit dashboard: every page renders, and its figures are those of aurum.service."""

from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import func, select
from streamlit.testing.v1 import AppTest

from aurum import db, service
from aurum.dashboard.ask_page import FIGURES_TITLE, TOGGLE_KEY
from aurum.dashboard.components import fmt_amount, md_escape
from aurum.importer import import_paths
from aurum.portfolio_generator import generate_portfolio
from aurum.scope import Scope

APP = str(Path(__file__).resolve().parents[1] / "src" / "aurum" / "dashboard" / "app.py")
PAGES = ["Overview", "Projects", "Import history", "Exceptions", "Reports", "Ask Aurum"]


@pytest.fixture(scope="module")
def db_path(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("dashboard")
    generate_portfolio(root / "portfolio", count=6)
    path = root / "dashboard.sqlite"
    engine = db.create_db_engine(path)
    import_paths(engine, [root / "portfolio"], operator="test")
    engine.dispose()
    return path


@pytest.fixture
def engine(db_path):
    engine = db.create_db_engine(db_path)
    yield engine
    engine.dispose()


@pytest.fixture
def app(db_path, monkeypatch) -> AppTest:
    monkeypatch.setenv("AURUM_DB_PATH", str(db_path))
    monkeypatch.setenv("AURUM_OPERATOR", "dashboard-test")
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state[TOGGLE_KEY] = False  # offline mode: no call to a local model
    return at.run()


def go_to(at: AppTest, page: str) -> AppTest:
    return at.sidebar.radio(key="page").set_value(page).run()


def metric_values(at: AppTest) -> dict[str, str]:
    return {m.label: m.value for m in at.metric}


def all_text(at: AppTest) -> str:
    parts = [e.value for e in (*at.text, *at.markdown, *at.caption, *at.warning, *at.info)]
    return "\n".join(str(p) for p in parts)


def test_every_page_renders_with_the_synthetic_data_banner(app):
    for page in PAGES:
        at = go_to(app, page)
        assert not at.exception, page
        assert any("Synthetic demo data" in i.value for i in at.info), page


def test_overview_shows_the_portfolio_totals_of_the_service(app, engine):
    with engine.connect() as conn:
        totals = service.portfolio(conn).totals
    assert totals
    shown = metric_values(app)
    for t in totals:
        assert shown[f"Retained ({t.currency})"] == fmt_amount(t.retained)
        assert shown[f"Budget ({t.currency})"] == fmt_amount(t.budget)
        assert shown[f"Balance ({t.currency})"] == fmt_amount(t.balance)


def test_filters_give_the_figures_of_the_same_scope(app, engine):
    with engine.connect() as conn:
        donor = service.filter_options(conn).donors[0]
        scope = Scope(period_start=date(2025, 1, 1), period_end=date(2025, 12, 31), donor=donor)
        expected = service.portfolio(conn, scope).totals
    assert expected
    app.sidebar.selectbox(key="filter_donor").set_value(donor)
    app.sidebar.date_input(key="filter_start").set_value(scope.period_start)
    at = app.sidebar.date_input(key="filter_end").set_value(scope.period_end).run()
    assert not at.exception
    shown = metric_values(at)
    for t in expected:
        assert shown[f"Retained ({t.currency})"] == fmt_amount(t.retained)
        assert shown[f"Budget ({t.currency})"] == fmt_amount(t.budget)
    assert any("WHOLE project duration" in w.value for w in at.warning)
    assert md_escape(donor) in all_text(at)


def test_project_drill_down_reaches_the_excel_source(app, engine):
    at = go_to(app, "Projects")
    with engine.connect() as conn:
        project_id = service.portfolio(conn).projects[0].project_id
        row_id = service.expenses(conn, Scope(project_id=project_id))[0].row_id
        trace = service.trace(conn, row_id)
    at = at.selectbox(key="project_select").set_value(project_id).run()
    at = at.selectbox(key="trace_row").set_value(row_id).run()
    assert not at.exception
    text = all_text(at)
    assert trace.excel_location in text
    assert trace.sha256 in text


def test_review_form_records_a_review_on_a_pending_row(app, engine):
    at = go_to(app, "Exceptions")
    row_id = at.selectbox(key="review_row").value
    at.radio(key="review_decision").set_value("Reject")
    at.text_area(key="review_reason").input("Supporting document not provided")
    submit = next(b for b in at.button if b.label == "Record the review")
    at = submit.click().run()
    assert not at.exception
    with engine.connect() as conn:
        reviews = conn.execute(
            select(db.row_review.c.decision, db.row_review.c.operator).where(
                db.row_review.c.expense_row_id == row_id
            )
        ).all()
        count = conn.execute(select(func.count()).select_from(db.row_review)).scalar()
    assert reviews == [("rejected", "dashboard-test")]
    assert count >= 1
    assert any(f"row #{row_id} rejected" in s.value for s in at.success)


def test_ask_aurum_answers_offline_with_verified_figures(app):
    at = go_to(app, "Ask Aurum")
    assert any("offline" in t.value for t in at.text)
    at = at.chat_input[0].set_value("What is the portfolio total?").run()
    assert not at.exception
    assert any(s.value == FIGURES_TITLE for s in at.subheader)
    figures = at.dataframe[0].value
    assert len(figures) > 0
    assert list(figures.columns) == ["Figure", "Value", "Source"]
