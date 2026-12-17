"""Column, sheet and field variants: recognised from explicit alias lists, never guessed."""

import re
from datetime import date
from pathlib import Path

import pytest
from openpyxl import Workbook

from aurum import rules
from aurum.excel_reader import WorkbookError, read_workbook
from aurum.importer import load_file
from aurum.workbook_format import normalize_header


@pytest.mark.parametrize(
    ("text", "normalised"),
    [
        ("Montant (EUR)", "montant_eur"),
        ("  Pièce n° ", "piece_n"),
        ("Date de début", "date_de_debut"),
        ("Amount EUR", "amount_eur"),
        ("Ligne budgétaire", "ligne_budgetaire"),
        (None, ""),
    ],
)
def test_headers_are_normalised(text, normalised):
    assert normalize_header(text) == normalised


def workbook(path: Path, expense_rows, sheet="Expenses", budget_rows=None, budget=1000):
    book = Workbook()
    project = book.active
    project.title = "Projet"
    for label, value in [
        ("Code projet", "p-1"),
        ("Intitulé", "Demo"),
        ("Bailleur", "Demo"),
        ("Programme", "Demo"),
        ("Pays", "Demo"),
        ("Secteur", "Demo"),
        ("Date de début", date(2026, 1, 1)),
        ("Date de fin", date(2026, 12, 31)),
        ("Budget approuvé", budget),
        ("Devise", "EUR"),
    ]:
        project.append([label, value])
    expenses = book.create_sheet(sheet)
    for row in expense_rows:
        expenses.append(row)
    if budget_rows is not None:
        sheet_budget = book.create_sheet("Budget")
        for row in budget_rows:
            sheet_budget.append(row)
    book.save(path)
    return path


FR_HEADER = [
    "N° pièce",
    "Date facture",
    "Fournisseur",
    "Ligne budgétaire",
    "Montant (EUR)",
    "Devise",
    "Justificatif",
]
FR_ROW = ["R-1", date(2026, 3, 1), "Demo", "TRAIN", 100, "EUR", "D-1"]


def parse(path: Path):
    return read_workbook(path.name, path.read_bytes())


def test_french_workbook_with_title_rows_is_understood(tmp_path):
    path = workbook(tmp_path / "fr.xlsx", [["Relevé"], [], FR_HEADER, FR_ROW], sheet="Dépenses")
    parsed = parse(path)
    assert parsed.header.row_number == 3 and parsed.expense_sheet == "Dépenses"
    [row] = parsed.expense_rows
    assert row.row_number == 4 and row.value("amount") == 100
    assert parsed.project_values["project_id"] == "p-1"


def test_two_columns_with_the_same_meaning_are_refused(tmp_path):
    header = [*FR_HEADER, "Amount"]
    path = workbook(tmp_path / "x.xlsx", [header, [*FR_ROW, 5]])
    with pytest.raises(WorkbookError) as error:
        parse(path)
    assert error.value.code == "AMBIGUOUS_COLUMN"


def test_two_sheets_with_the_same_meaning_are_refused(tmp_path):
    path = workbook(tmp_path / "x.xlsx", [FR_HEADER, FR_ROW])
    from openpyxl import load_workbook

    book = load_workbook(path)
    book.create_sheet("Dépenses")
    book.save(path)
    with pytest.raises(WorkbookError) as error:
        parse(path)
    assert error.value.code == "AMBIGUOUS_SHEET"


def test_header_too_far_down_is_reported_as_missing_columns(tmp_path):
    path = workbook(tmp_path / "x.xlsx", [[] for _ in range(10)] + [FR_HEADER, FR_ROW])
    with pytest.raises(WorkbookError) as error:
        parse(path)
    assert error.value.code == "MISSING_EXPENSE_COLUMN"


def test_budget_lines_must_add_up_to_the_approved_budget(tmp_path):
    lines = [["Code", "Libellé", "Montant"], ["TRAIN", "Training", 600], ["EQUIP", "Kit", 300]]
    path = workbook(tmp_path / "x.xlsx", [FR_HEADER, FR_ROW], budget_rows=lines)
    item = load_file(path)
    assert item.error.code == "BUDGET_LINES_MISMATCH"


def test_repeated_budget_line_code_is_refused(tmp_path):
    lines = [["Code", "Libellé", "Montant"], ["TRAIN", "A", 500], ["train", "B", 500]]
    item = load_file(workbook(tmp_path / "x.xlsx", [FR_HEADER, FR_ROW], budget_rows=lines))
    assert item.error.code == "INVALID_BUDGET_LINE"


def test_expenses_must_use_an_approved_budget_line(tmp_path):
    lines = [["Code", "Libellé", "Montant"], ["TRAIN", "Training", 1000]]
    rows = [
        FR_HEADER,
        FR_ROW,
        ["R-2", date(2026, 3, 2), "Demo", "OTHER", 50, "EUR", "D-2"],
        ["R-3", date(2026, 3, 3), "Demo", None, 50, "EUR", "D-3"],
    ]
    item = load_file(workbook(tmp_path / "x.xlsx", rows, budget_rows=lines))
    assert item.error is None and item.project_id == "P-1"
    context = rules.ProjectContext(
        "P-1", "EUR", date(2026, 1, 1), date(2026, 12, 31), frozenset({"train"})
    )
    checked = rules.check_rows(item.parsed.expense_rows, context)
    assert [c.decision.value for c in checked] == ["accepted", "pending", "pending"]
    assert {i.rule_code for i in checked[2].issues} == {"UNKNOWN_BUDGET_LINE"}


def test_every_rule_code_has_guidance():
    source = Path(rules.__file__).read_text(encoding="utf-8")
    codes = set(re.findall(r'\.add\(\s*"([A-Z_]+)"', source))
    codes |= {"DUPLICATE_EXACT", "REFERENCE_REUSED", "REFERENCE_ON_REJECTED_ROW"}
    assert codes and codes <= set(rules.RULE_GUIDANCE)
