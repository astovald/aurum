"""Synthetic workbook generator. All organisations, donors, suppliers and projects are fictional.

The generated files are byte-for-byte reproducible: same seed -> same SHA-256.
This matters because the importer identifies a file version by its hash.
"""

import io
import random
import re
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook

from aurum.workbook_format import EXPENSE_COLUMNS, EXPENSES_SHEET, PROJECT_SHEET

DEFAULT_SEED = 20260101
FIXED_TIMESTAMP = datetime(2026, 1, 1, 0, 0, 0)
_ZIP_TIMESTAMP = (2026, 1, 1, 0, 0, 0)

FICTIONAL_SUPPLIERS = (
    "Fictional Seeds Cooperative",
    "Demo Agro Training Ltd",
    "Sample Irrigation Works",
    "Placeholder Solar Supplies",
    "Example Logistics SARL",
    "Mock Field Services",
)


@dataclass(frozen=True)
class ProjectSpec:
    project_id: str
    project_name: str
    donor: str
    programme: str
    country: str
    sector: str
    start_date: date
    end_date: date
    approved_budget: Decimal
    currency: str = "EUR"


@dataclass(frozen=True)
class ExpenseSpec:
    """One row of the Expenses sheet. Values are written as-is, even invalid ones."""

    reference: object
    date: object
    supplier: object
    category: object
    amount: object
    currency: object
    document_ref: object

    def as_row(self) -> list[object]:
        return [getattr(self, column) for column in EXPENSE_COLUMNS]


def write_project_workbook(
    path: Path, project: ProjectSpec, expenses: Sequence[ExpenseSpec], overwrite: bool = False
) -> Path:
    """Write one project workbook to ``path`` (reproducible bytes).

    An existing file with different content is never replaced silently: that would
    change a source file. Pass overwrite=True to do it deliberately.
    """
    workbook = Workbook()
    project_sheet = workbook.active
    project_sheet.title = PROJECT_SHEET
    project_sheet.append(["field", "value"])
    for field, value in _project_rows(project):
        project_sheet.append([field, value])

    expense_sheet = workbook.create_sheet(EXPENSES_SHEET)
    expense_sheet.append(list(EXPENSE_COLUMNS))
    for expense in expenses:
        expense_sheet.append(expense.as_row())

    workbook.properties.creator = "AURUM synthetic data generator"
    workbook.properties.created = FIXED_TIMESTAMP
    buffer = io.BytesIO()
    workbook.save(buffer)
    content = _make_reproducible(buffer.getvalue())
    if path.exists() and not overwrite and path.read_bytes() != content:
        raise FileExistsError(f"{path} exists with different content")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _project_rows(project: ProjectSpec) -> list[tuple[str, object]]:
    return [
        ("project_id", project.project_id),
        ("project_name", project.project_name),
        ("donor", project.donor),
        ("programme", project.programme),
        ("country", project.country),
        ("sector", project.sector),
        ("start_date", project.start_date),
        ("end_date", project.end_date),
        ("approved_budget", project.approved_budget),
        ("currency", project.currency),
    ]


def _make_reproducible(xlsx_bytes: bytes) -> bytes:
    """Rewrite the zip so identical content gives identical bytes on every OS.

    An .xlsx file is a zip archive. Three things would otherwise vary between runs or
    machines: entry timestamps, the "created on" OS marker (Windows vs Unix) and the
    compressed bytes (zlib versions differ). So timestamps and OS marker are fixed, and
    entries are stored uncompressed (still a valid .xlsx, just slightly larger).
    """
    source = zipfile.ZipFile(io.BytesIO(xlsx_bytes))
    output = io.BytesIO()
    with source, zipfile.ZipFile(output, "w", zipfile.ZIP_STORED) as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "docProps/core.xml":
                data = _fix_modified_timestamp(data)
            fixed = zipfile.ZipInfo(info.filename, date_time=_ZIP_TIMESTAMP)
            fixed.compress_type = zipfile.ZIP_STORED
            fixed.create_system = 3  # Unix, whatever the current OS
            fixed.external_attr = 0o100644 << 16  # regular file, rw-r--r--
            target.writestr(fixed, data)
    return output.getvalue()


def _fix_modified_timestamp(core_xml: bytes) -> bytes:
    stamp = FIXED_TIMESTAMP.strftime("%Y-%m-%dT%H:%M:%SZ").encode()
    return re.sub(
        rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)",
        rb"\g<1>" + stamp + rb"\g<2>",
        core_xml,
    )


# --- Milestone 1 reference portfolio -------------------------------------------------------

REFERENCE_FILE_NAMES = {
    "AGR-SN-001": "AGR-SN-001_agroecology_seed_network.xlsx",
    "AGR-KE-002": "AGR-KE-002_smallholder_irrigation_pilot.xlsx",
    "ENE-PE-003": "ENE-PE-003_solar_minigrid_feasibility.xlsx",
}


def reference_portfolio(seed: int = DEFAULT_SEED) -> list[tuple[ProjectSpec, list[ExpenseSpec]]]:
    """The milestone 1 reference case (see docs/FINANCE.md, 'Reference case').

    Project A: budget 10,000; valid expenses 4,000 + 3,500; plus an exact duplicate row.
    Project B: budget 5,000; valid expenses 3,000 + 2,500 (= 5,500, overrun 500);
               plus one row with an invalid amount.
    Project C: budget 0; no expense.
    The seed only picks fictional supplier names; amounts and dates are fixed.
    """
    rng = random.Random(seed)

    def supplier() -> str:
        return rng.choice(FICTIONAL_SUPPLIERS)

    project_a = ProjectSpec(
        project_id="AGR-SN-001",
        project_name="Agroecology Seed Network",
        donor="Northwind Development Fund (fictional)",
        programme="Sustainable Food Systems Programme",
        country="Senegal",
        sector="Sustainable agriculture",
        start_date=date(2026, 1, 1),
        end_date=date(2027, 12, 31),
        approved_budget=Decimal("10000.00"),
    )
    expense_a1 = ExpenseSpec(
        "EXP-A-001",
        date(2026, 2, 10),
        supplier(),
        "Seeds and inputs",
        Decimal("4000.00"),
        "EUR",
        "DOC-A-001",
    )
    expense_a2 = ExpenseSpec(
        "EXP-A-002",
        date(2026, 4, 22),
        supplier(),
        "Farmer training",
        Decimal("3500.00"),
        "EUR",
        "DOC-A-002",
    )
    expenses_a = [expense_a1, expense_a2, expense_a1]  # third row: exact duplicate

    project_b = ProjectSpec(
        project_id="AGR-KE-002",
        project_name="Smallholder Irrigation Pilot",
        donor="Northwind Development Fund (fictional)",
        programme="Sustainable Food Systems Programme",
        country="Kenya",
        sector="Sustainable agriculture",
        start_date=date(2026, 1, 1),
        end_date=date(2026, 12, 31),
        approved_budget=Decimal("5000.00"),
    )
    expenses_b = [
        ExpenseSpec(
            "EXP-B-001",
            date(2026, 3, 5),
            supplier(),
            "Irrigation equipment",
            Decimal("3000.00"),
            "EUR",
            "DOC-B-001",
        ),
        ExpenseSpec(
            "EXP-B-002",
            date(2026, 6, 18),
            supplier(),
            "Installation services",
            Decimal("2500.00"),
            "EUR",
            "DOC-B-002",
        ),
        ExpenseSpec(
            "EXP-B-003",
            date(2026, 7, 1),
            supplier(),
            "Transport",
            "N/A",
            "EUR",
            "DOC-B-003",
        ),  # invalid amount: must be rejected, never counted
    ]

    project_c = ProjectSpec(
        project_id="ENE-PE-003",
        project_name="Solar Mini-Grid Feasibility",
        donor="Aldergrove Climate Trust (fictional)",
        programme="Clean Energy Access Programme",
        country="Peru",
        sector="Renewable energy",
        start_date=date(2026, 9, 1),
        end_date=date(2027, 8, 31),
        approved_budget=Decimal("0.00"),
    )
    return [(project_a, expenses_a), (project_b, expenses_b), (project_c, [])]


def generate_reference_workbooks(
    out_dir: Path, seed: int = DEFAULT_SEED, overwrite: bool = False
) -> list[Path]:
    paths = []
    for project, expenses in reference_portfolio(seed):
        path = out_dir / REFERENCE_FILE_NAMES[project.project_id]
        paths.append(write_project_workbook(path, project, expenses, overwrite))
    return paths
