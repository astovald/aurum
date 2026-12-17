"""Compare before replacing, and the milestone 2 commands end to end."""

import pytest

from aurum.cli import main
from aurum.compare import compare_with_active
from aurum.portfolio_generator import generate_portfolio


@pytest.fixture
def portfolio_db(tmp_path, capsys):
    db_path, data = tmp_path / "m2.sqlite", tmp_path / "portfolio"
    generate_portfolio(data, count=6)
    assert main(["--db", str(db_path), "import", str(data)]) == 0
    capsys.readouterr()
    return db_path, data


def run(capsys, *args) -> tuple[int, str]:
    code = main([str(a) for a in args])
    return code, capsys.readouterr().out


def test_compare_lists_row_changes_without_importing(portfolio_db, engine, capsys):
    db_path, data = portfolio_db
    updates = data.parent / "portfolio_updates"
    code, out = run(capsys, "--db", db_path, "compare", updates / "AGR-SN-100_v2.xlsx")
    assert code == 0 and "added    EXP-AGR-SN-100-V2-001" in out and "Nothing was imported" in out
    code, out = run(capsys, "--db", db_path, "compare", data / "AGR-SN-100.xlsx")
    assert "identical" in out
    code, out = run(
        capsys, "--db", db_path, "compare", updates / "broken_missing_amount_column.xlsx"
    )
    assert "MISSING_EXPENSE_COLUMN" in out


def test_compare_of_a_project_not_yet_imported(tmp_path, engine):
    generate_portfolio(tmp_path / "p", count=1, with_updates=False)
    with engine.connect() as conn:
        result = compare_with_active(conn, tmp_path / "p" / "AGR-SN-100.xlsx")
    assert result.status == "new_project"


def test_exceptions_review_trace_and_project_commands(portfolio_db, capsys):
    db_path, _ = portfolio_db
    code, out = run(capsys, "--db", db_path, "exceptions", "--severity", "pending")
    assert code == 0 and "never evidence of fraud" in out
    row = next(line.split()[0][1:] for line in out.splitlines() if line.startswith("#"))
    code, out = run(capsys, "--db", db_path, "review", row, "--accept", "--reason", "checked")
    assert code == 0 and "accepted" in out
    code, out = run(capsys, "--db", db_path, "trace", "--row", row)
    assert code == 0 and "Review          : accepted" in out
    code, out = run(capsys, "--db", db_path, "project", "agr-sn-100")
    assert code == 0 and "Budget!row" in out
    code, out = run(capsys, "--db", db_path, "reconcile", "--all")
    assert code == 0 and "MISMATCH" not in out


def test_review_refusal_exits_with_error(portfolio_db, capsys):
    db_path, _ = portfolio_db
    assert main(["--db", str(db_path), "review", "1", "--accept", "--reason", "x"]) == 2


def test_benchmark_command_uses_a_temporary_database(portfolio_db, capsys):
    db_path, data = portfolio_db
    size_before = db_path.stat().st_size
    code, out = run(capsys, "benchmark", data, "--repeat", "1")
    assert code == 0 and "Valid for this machine and data set only" in out
    assert db_path.stat().st_size == size_before


def test_generate_profiles_write_a_manifest(tmp_path, capsys):
    out = tmp_path / "set"
    code, text = run(capsys, "generate", "--profile", "scale", "--count", "5", "--out", out)
    assert code == 0 and len(list(out.iterdir())) == 5
    assert (tmp_path / "set_manifest.json").exists()
