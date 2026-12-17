"""The documentation stays consistent with the code it describes.

docs/INDICATORS.md must cover every indicator of the dictionary, and docs/POWERBI.md every
export and every column of the two main exports, so that adding an indicator or a column
without documenting it fails the test suite.
"""

from pathlib import Path

import pytest

from aurum.exports import EXPENSE_COLUMNS, EXPORTS, PROJECT_COLUMNS
from aurum.indicators import INDICATORS

DOCS = Path(__file__).resolve().parent.parent / "docs"


def read_doc(name: str) -> str:
    return (DOCS / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", [indicator.name for indicator in INDICATORS])
def test_every_indicator_is_documented(name):
    assert name in read_doc("INDICATORS.md")


def test_indicator_dictionary_points_to_finance_rules():
    assert "FINANCE.md" in read_doc("INDICATORS.md")


@pytest.mark.parametrize("name", list(EXPORTS))
def test_every_export_is_in_the_power_bi_recipe(name):
    assert name in read_doc("POWERBI.md")


@pytest.mark.parametrize("column", PROJECT_COLUMNS + EXPENSE_COLUMNS)
def test_every_project_and_expense_column_is_in_the_power_bi_recipe(column):
    assert column in read_doc("POWERBI.md")


def test_power_bi_recipe_states_it_was_not_tested_in_power_bi():
    assert "not tested in Power BI" in read_doc("POWERBI.md")
