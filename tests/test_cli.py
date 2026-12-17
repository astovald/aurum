from aurum.cli import main
from aurum.db import create_db_engine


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
    create_db_engine(tmp_path / "empty.sqlite").dispose()
    code, out = run(capsys, "--db", str(tmp_path / "empty.sqlite"), "report")
    assert code == 0 and "No project imported yet" in out


def test_mistyped_database_path_is_refused_not_created(tmp_path, capsys):
    missing = tmp_path / "typo.sqlite"
    assert main(["--db", str(missing), "report"]) == 2
    assert "no database at" in capsys.readouterr().err and not missing.exists()


def test_import_exit_code_signals_rejected_files(tmp_path, capsys):
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "broken.xlsx").write_bytes(b"not a workbook")
    assert main(["--db", str(tmp_path / "x.sqlite"), "import", str(tmp_path / "in")]) == 1


def test_generate_rejects_meaningless_counts(tmp_path, capsys):
    assert main(["generate", "--profile", "scale", "--count", "0", "--out", str(tmp_path)]) == 2
    assert main(["generate", "--count", "5", "--out", str(tmp_path)]) == 2


def test_help_works_for_every_command(capsys):
    import pytest

    from aurum.cli import build_parser

    parser = build_parser()
    commands = parser._subparsers._group_actions[0].choices  # noqa: SLF001
    for argv in (["--help"], *([name, "--help"] for name in commands)):
        with pytest.raises(SystemExit) as stop:
            main(argv)
        assert stop.value.code == 0, argv
    assert "report" in capsys.readouterr().out


def test_api_and_dashboard_refuse_a_missing_database(tmp_path, capsys):
    missing = tmp_path / "typo.sqlite"
    assert main(["--db", str(missing), "api"]) == 2
    assert main(["--db", str(missing), "dashboard"]) == 2
    assert not missing.exists()
