from aurum.cli import main


def run(capsys, *args) -> tuple[int, str]:
    code = main(list(args))
    return code, capsys.readouterr().out


def test_cli_reproduces_the_reference_report(tmp_path, capsys):
    db_path, data = str(tmp_path / "cli.sqlite"), str(tmp_path / "data")
    assert run(capsys, "generate", "--out", data)[0] == 0
    code, out = run(capsys, "--db", db_path, "import", data)
    assert code == 0 and out.count("imported") == 3

    code, out = run(capsys, "--db", db_path, "report")
    assert "Synthetic demo data" in out
    assert "budget 15,000.00 EUR | retained 13,000.00 EUR | balance 2,000.00 EUR" in out
    assert "utilization 86.67%" in out
    assert "OVER BUDGET by 500.00 EUR" in out
    assert "No budget (rate not computable)" in out

    code, out = run(capsys, "--db", db_path, "trace", "AGR-SN-001", "EXP-A-002")
    assert code == 0 and "Expenses!row 3" in out

    code, out = run(capsys, "--db", db_path, "reconcile")
    assert code == 0 and "MISMATCH" not in out
    assert "Report vs files: OK for all 3 projects" in out


def test_replace_without_reason_is_refused(tmp_path, capsys):
    code = main(["--db", str(tmp_path / "x.sqlite"), "import", str(tmp_path), "--replace"])
    assert code == 2


def test_report_on_empty_database_explains_next_step(tmp_path, capsys):
    code, out = run(capsys, "--db", str(tmp_path / "empty.sqlite"), "report")
    assert code == 0 and "No project imported yet" in out
