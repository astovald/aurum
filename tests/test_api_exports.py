"""Milestone 3: one scope, one service; the API, the exports and the report agree."""

import csv
import io
import json
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from aurum import service
from aurum.api import create_app
from aurum.db import create_db_engine
from aurum.exports import EXPORTS, export_all, export_csv, safe_cell
from aurum.finance import load_project_financials
from aurum.importer import import_paths
from aurum.portfolio_generator import generate_portfolio
from aurum.scope import Scope, ScopeError

PERIOD = Scope(period_start=date(2026, 1, 1), period_end=date(2026, 6, 30))


@pytest.fixture(scope="module")
def db_path(tmp_path_factory):
    root = tmp_path_factory.mktemp("m3")
    generate_portfolio(root / "portfolio", count=8, with_updates=False)
    path = root / "m3.sqlite"
    engine = create_db_engine(path)
    import_paths(engine, [root / "portfolio"], operator="test")
    engine.dispose()
    return path


@pytest.fixture(scope="module")
def conn(db_path):
    engine = create_db_engine(db_path)
    with engine.connect() as connection:
        yield connection
    engine.dispose()


@pytest.fixture(scope="module")
def client(db_path):
    app = create_app(db_path)
    with TestClient(app, base_url="http://127.0.0.1") as test_client:
        yield test_client
    app.state.engine.dispose()


def parse_csv(text: str) -> list[dict]:
    return list(csv.DictReader(io.StringIO(text)))


# --- scope -----------------------------------------------------------------------------------


def test_period_filters_expenses_but_never_the_budget(conn):
    everything = {p.project_id: p for p in load_project_financials(conn)}
    in_period = {p.project_id: p for p in load_project_financials(conn, PERIOD)}
    assert {k: p.budget_cents for k, p in in_period.items()} == {
        k: p.budget_cents for k, p in everything.items()
    }
    assert sum(p.retained_cents for p in in_period.values()) < sum(
        p.retained_cents for p in everything.values()
    )
    retained_by_dates = sum(
        e.amount_cents for e in service.expenses(conn, PERIOD, limit=None) if e.counted_in_totals
    )
    assert retained_by_dates == sum(p.retained_cents for p in in_period.values())


def test_project_filters_select_projects(conn):
    sector = service.filter_options(conn).sectors[0]
    summary = service.portfolio(conn, Scope(sector=sector))
    assert summary.projects and {p.sector for p in summary.projects} == {sector}


def test_invalid_scope_is_refused():
    with pytest.raises(ScopeError):
        Scope(period_start=date(2026, 6, 1), period_end=date(2026, 1, 1))
    with pytest.raises(ScopeError):
        Scope(country="   ")


# --- exports ---------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["=1+1", "+SUM(A1)", "-2+3", "@cmd", "\tx", '=HYPERLINK("x")'])
def test_text_that_looks_like_a_formula_is_neutralised(value):
    assert safe_cell(value).startswith("'")


def test_numbers_and_plain_text_are_kept():
    assert safe_cell(Decimal("-500.00")) == "-500.00"
    assert safe_cell(-12) == "-12"
    assert safe_cell("Demo supplier") == "Demo supplier"
    assert safe_cell(None) == ""


def test_project_export_has_the_same_figures_as_the_screen(conn):
    summary = service.portfolio(conn, PERIOD)
    rows = parse_csv(export_csv(conn, "projects", PERIOD))
    assert [r["project_id"] for r in rows] == [p.project_id for p in summary.projects]
    assert sum(int(r["retained_cents"]) for r in rows) == summary.totals[0].retained_cents
    assert sum(Decimal(r["budget"]) for r in rows) == summary.totals[0].budget


def test_expense_export_rebuilds_retained_expenses(conn):
    rows = parse_csv(export_csv(conn, "expenses"))
    counted = sum(int(r["amount_cents"]) for r in rows if r["counted_in_totals"] == "true")
    assert counted == service.portfolio(conn).totals[0].retained_cents


def test_export_all_writes_every_file_and_a_checkable_manifest(conn, tmp_path):
    manifest_path = export_all(conn, tmp_path, PERIOD)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert set(manifest["files"]) == {f"{name}.csv" for name in EXPORTS}
    assert manifest["scope"]["filters"]["period_start"] == "2026-01-01"
    projects = (tmp_path / "projects.csv").read_text(encoding="utf-8-sig")
    assert manifest["files"]["projects.csv"]["rows"] == len(parse_csv(projects))
    assert (
        Decimal(manifest["totals"][0]["retained"])
        == service.portfolio(conn, PERIOD).totals[0].retained
    )
    assert (tmp_path / "projects.csv").read_bytes().startswith(b"\xef\xbb\xbf")  # UTF-8 BOM


# --- API ---------------------------------------------------------------------------------------


def test_api_portfolio_matches_the_service(client, conn):
    body = client.get(
        "/portfolio", params={"period_start": "2026-01-01", "period_end": "2026-06-30"}
    ).json()
    expected = service.portfolio(conn, PERIOD)
    assert Decimal(body["totals"][0]["retained"]) == expected.totals[0].retained
    assert body["scope"]["budget_note"].startswith("Budget = approved budget for the WHOLE")


def test_api_project_trace_and_exports(client, conn):
    project_id = service.portfolio(conn).projects[0].project_id
    detail = client.get(f"/projects/{project_id.lower()}").json()
    assert detail["project"]["project_id"] == project_id and detail["budget_lines"]
    expense = client.get("/expenses", params={"project": project_id, "limit": 1}).json()[0]
    trace = client.get(f"/rows/{expense['row_id']}/trace").json()
    assert trace["excel_location"] == expense["excel_location"]
    csv_text = client.get("/exports/projects.csv").text
    assert csv_text.startswith("\ufeff")  # UTF-8 BOM, like the files and the dashboard
    assert csv_text.removeprefix("\ufeff") == export_csv(conn, "projects")


def test_api_validates_and_bounds_its_inputs(client):
    assert client.get("/portfolio", params={"period_start": "not-a-date"}).status_code == 422
    assert (
        client.get(
            "/portfolio", params={"period_start": "2026-06-01", "period_end": "2026-01-01"}
        ).status_code
        == 422
    )
    assert client.get("/expenses", params={"limit": 5000}).status_code == 422
    assert client.get("/expenses", params={"decision": "drop table"}).status_code == 422
    assert client.get("/projects/NOPE-000").status_code == 404
    assert client.get("/exports/secrets.csv").status_code == 404


def test_api_is_read_only(client):
    for method in ("post", "put", "patch", "delete"):
        assert getattr(client, method)("/portfolio").status_code == 405
    assert client.get("/health").json()["status"] == "ok"


def test_api_refuses_foreign_host_headers(client):
    """DNS rebinding: a page on another domain must not read the local API."""
    assert client.get("/health", headers={"Host": "attacker.example"}).status_code == 400
    assert client.get("/health", headers={"Host": "localhost:8000"}).status_code == 200


def test_api_bounds_identifiers_and_offsets(client):
    assert client.get("/projects/" + "A" * 41).status_code == 422
    assert client.get("/rows/99999999999999999999/trace").status_code == 422
    assert client.get("/expenses", params={"offset": 10**12}).status_code == 422
    page_1 = client.get("/expenses", params={"limit": 5}).json()
    page_2 = client.get("/expenses", params={"limit": 5, "offset": 5}).json()
    assert len(page_1) == 5 and {e["row_id"] for e in page_1}.isdisjoint(
        {e["row_id"] for e in page_2}
    )
