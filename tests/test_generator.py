import hashlib

import pytest
from openpyxl import load_workbook

from aurum.generator import REFERENCE_FILE_NAMES, generate_reference_workbooks


def digests(paths):
    return [hashlib.sha256(p.read_bytes()).hexdigest() for p in paths]


def test_generation_is_byte_for_byte_reproducible(tmp_path):
    first = generate_reference_workbooks(tmp_path / "one")
    second = generate_reference_workbooks(tmp_path / "two")
    assert digests(first) == digests(second)


# Golden digests, checked identical on Windows (Python 3.13) and Ubuntu (Python 3.12)
# with openpyxl 3.1.5. If an openpyxl upgrade changes its XML output, regenerate them
# deliberately and note it in docs/PLAN.md.
GOLDEN_SHA256 = {
    "AGR-SN-001_agroecology_seed_network.xlsx": "895290c374b799f2",
    "AGR-KE-002_smallholder_irrigation_pilot.xlsx": "a195be43ed500268",
    "ENE-PE-003_solar_minigrid_feasibility.xlsx": "b51f927e074ae4a5",
}


def test_reference_workbooks_match_golden_digests_on_every_os(tmp_path):
    paths = generate_reference_workbooks(tmp_path)
    actual = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()[:16] for p in paths}
    assert actual == GOLDEN_SHA256


def test_a_different_seed_gives_different_files(tmp_path):
    base = generate_reference_workbooks(tmp_path / "base", seed=1)
    other = generate_reference_workbooks(tmp_path / "other", seed=2)
    assert digests(base) != digests(other)


def test_reference_workbooks_have_the_expected_layout(tmp_path):
    paths = generate_reference_workbooks(tmp_path)
    assert sorted(p.name for p in paths) == sorted(REFERENCE_FILE_NAMES.values())
    workbook = load_workbook(paths[0], read_only=True)
    assert workbook.sheetnames == ["Project", "Expenses"]
    header = next(workbook["Expenses"].iter_rows(max_row=1, values_only=True))
    assert header == (
        "reference",
        "date",
        "supplier",
        "category",
        "amount",
        "currency",
        "document_ref",
    )
    workbook.close()


def test_generate_never_overwrites_a_different_file_silently(tmp_path):
    [first, *_] = generate_reference_workbooks(tmp_path)
    first.write_bytes(b"edited by someone")
    with pytest.raises(FileExistsError):
        generate_reference_workbooks(tmp_path)
    assert first.read_bytes() == b"edited by someone"
    generate_reference_workbooks(tmp_path, overwrite=True)
    assert first.read_bytes() != b"edited by someone"
