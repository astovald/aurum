from aurum.config import load_settings
from aurum.provenance import TotalsCheck
from aurum.reporting import clean, render_totals_check


def test_clean_neutralises_terminal_escapes_and_invisible_characters():
    hostile = "Supplier\x1b[2J\x1b]0;title\x07‮evil next"
    cleaned = clean(hostile)
    assert "\x1b" not in cleaned and "\x07" not in cleaned
    assert "‮" not in cleaned and " " not in cleaned
    assert cleaned.startswith("Supplier")


def test_clean_keeps_ordinary_accented_text():
    assert clean("Coopérative São João") == "Coopérative São João"


def test_totals_check_reports_mismatches():
    text = render_totals_check([TotalsCheck("P-1", 100, 100), TotalsCheck("P-2", 100, 90)])
    assert "MISMATCH for 1 project" in text and "P-2" in text


def test_settings_come_from_environment_with_safe_defaults():
    assert str(load_settings({}).db_path).replace("\\", "/") == "var/aurum.sqlite"
    custom = load_settings({"AURUM_DB_PATH": "x.sqlite", "AURUM_OPERATOR": "reviewer"})
    assert (custom.db_path.name, custom.operator) == ("x.sqlite", "reviewer")
