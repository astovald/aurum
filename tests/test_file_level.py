"""Problems with a file as a whole: the file is rejected with a precise reason code and
nothing from it is stored."""

import io
import zipfile
from dataclasses import replace

import pytest
from sqlalchemy import func, select

from aurum import db
from aurum.generator import reference_portfolio, write_project_workbook
from aurum.importer import import_paths


def outcome_of(engine, path) -> tuple[str, str, int]:
    [result] = import_paths(engine, [path], operator="test").files
    with engine.connect() as conn:
        rows = conn.execute(select(func.count()).select_from(db.expense_row)).scalar()
    return result.outcome, result.code, rows


def project_a():
    return reference_portfolio()[0]


def valid_workbook(tmp_path, name="valid.xlsx", **project_changes):
    project, expenses = project_a()
    return write_project_workbook(tmp_path / name, replace(project, **project_changes), expenses)


def test_macro_enabled_extension_is_refused(tmp_path, engine):
    path = tmp_path / "project.xlsm"
    path.write_bytes(valid_workbook(tmp_path).read_bytes())  # valid content, wrong type
    assert outcome_of(engine, path) == ("rejected", "UNSUPPORTED_FILE_TYPE", 0)


def test_xlsx_containing_a_macro_project_is_refused(tmp_path, engine):
    source = valid_workbook(tmp_path).read_bytes()
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(source)) as src, zipfile.ZipFile(buffer, "w") as dst:
        for info in src.infolist():
            dst.writestr(info, src.read(info.filename))
        dst.writestr("xl/vbaProject.bin", b"fake macro project")
    path = tmp_path / "disguised.xlsx"
    path.write_bytes(buffer.getvalue())
    assert outcome_of(engine, path) == ("rejected", "MACRO_CONTENT_REFUSED", 0)


def test_excel_lock_file_is_refused_with_its_own_code(tmp_path, engine):
    path = tmp_path / "~$valid.xlsx"
    path.write_bytes(b"lock")
    assert outcome_of(engine, path) == ("rejected", "EXCEL_LOCK_FILE", 0)


def test_corrupt_xlsx_is_refused(tmp_path, engine):
    path = tmp_path / "broken.xlsx"
    path.write_bytes(b"this is not a zip archive")
    assert outcome_of(engine, path) == ("rejected", "NOT_AN_XLSX", 0)


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"currency": "USD"}, "UNSUPPORTED_PROJECT_CURRENCY"),
        ({"end_date": project_a()[0].start_date.replace(year=2025)}, "INVALID_PROJECT_DATES"),
        ({"approved_budget": "1e30"}, "INVALID_BUDGET"),
        ({"approved_budget": -5}, "INVALID_BUDGET"),
        ({"project_id": "AGR SN 001; DROP"}, "INVALID_PROJECT_ID"),
    ],
)
def test_invalid_project_sheet_is_refused(tmp_path, engine, changes, code):
    path = valid_workbook(tmp_path, **changes)
    assert outcome_of(engine, path) == ("rejected", code, 0)
