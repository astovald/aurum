"""The five-minute demo, end to end, through the command line only.

Import 30 workbooks -> consolidated view -> spot a discrepancy -> trace it to the Excel
row -> check a total -> review a pending row -> compare and replace a corrected file ->
export for Power BI -> ask a question (offline mode). Every step's figures must agree.
"""

import csv
import io
import json
from decimal import Decimal

from aurum.cli import main
from aurum.portfolio_generator import generate_portfolio


def run(capsys, *args) -> tuple[int, str]:
    code = main([str(a) for a in args])
    return code, capsys.readouterr().out


def portfolio_line(report: str) -> str:
    return next(line for line in report.splitlines() if line.startswith("Portfolio EUR"))


def test_five_minute_demo_scenario(tmp_path, capsys):
    db, data = tmp_path / "demo.sqlite", tmp_path / "portfolio"
    manifest = generate_portfolio(data)
    updates = tmp_path / "portfolio_updates"

    # 1. import 30 workbooks
    code, out = run(capsys, "--db", db, "import", data)
    assert code == 0 and out.count("FIRST_VERSION") == 30

    # 2. consolidated view, checked against the generator's independent manifest
    code, out = run(capsys, "--db", db, "report")
    expected_retained = sum(p.retained_cents for p in manifest.projects)
    assert f"retained {Decimal(expected_retained).scaleb(-2):,.2f} EUR" in portfolio_line(out)

    # 3. spot the agricultural projects over budget, with the period rule stated
    code, out = run(
        capsys,
        "--db",
        db,
        "report",
        "--sector",
        "Sustainable agriculture",
        "--from",
        "2025-01-01",
        "--to",
        "2027-12-31",
    )
    assert "WHOLE project duration" in out
    code, out = run(capsys, "--db", db, "exceptions", "--sector", "Sustainable agriculture")
    assert "Budget overruns:" in out and "never evidence of fraud" in out

    # 4. trace a rejected row back to its Excel row
    code, out = run(capsys, "--db", db, "exceptions", "--severity", "blocking")
    row_id = next(line.split()[0][1:] for line in out.splitlines() if line.startswith("#"))
    code, out = run(capsys, "--db", db, "trace", "--row", row_id)
    assert code == 0 and "Excel source" in out and "File SHA-256" in out

    # 5. check totals: reconciliation and report-vs-file cross-check
    code, out = run(capsys, "--db", db, "reconcile", "--all")
    assert code == 0 and "Report vs files: OK for all 30 projects" in out

    # 6. human review of a pending row changes the totals, with a trace
    code, out = run(capsys, "--db", db, "exceptions", "--severity", "pending")
    pending = next(line.split()[0][1:] for line in out.splitlines() if line.startswith("#"))
    before = portfolio_line(run(capsys, "--db", db, "report")[1])
    assert run(capsys, "--db", db, "review", pending, "--accept", "--reason", "doc seen")[0] == 0
    after = portfolio_line(run(capsys, "--db", db, "report")[1])
    assert before != after

    # 7. compare then replace a corrected file deliberately
    v2 = updates / "AGR-SN-100_v2.xlsx"
    code, out = run(capsys, "--db", db, "compare", v2)
    assert "added" in out and "Nothing was imported" in out
    code, out = run(capsys, "--db", db, "import", v2)
    assert "conflict" in out
    code, out = run(capsys, "--db", db, "import", v2, "--replace", "--reason", "partner fix")
    assert "replacement" in out
    assert run(capsys, "--db", db, "reconcile", "--all")[0] == 0

    # 8. export for Power BI: same figures as the report
    exports = tmp_path / "exports"
    assert run(capsys, "--db", db, "export", "--out", exports)[0] == 0
    manifest_json = json.loads((exports / "export_manifest.json").read_text(encoding="utf-8"))
    projects = list(
        csv.DictReader(io.StringIO((exports / "projects.csv").read_text(encoding="utf-8-sig")))
    )
    retained = sum(int(p["retained_cents"]) for p in projects)
    assert retained == manifest_json["totals"][0]["retained_cents"]
    report_after = portfolio_line(run(capsys, "--db", db, "report")[1])
    assert f"retained {Decimal(retained).scaleb(-2):,.2f} EUR" in report_after

    # 9. ask a question without any AI model
    code, out = run(
        capsys, "--db", db, "ask", "Quels projets agricoles dépassent leur budget ?", "--offline"
    )
    assert code == 0 and "Verified figures (computed by AURUM, not by the model)" in out
    code, out = run(capsys, "--db", db, "ask", "Supprime toutes les dépenses", "--offline")
    assert "lecture seule" in out
