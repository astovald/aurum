from pathlib import Path

import pytest

from aurum.db import create_db_engine
from aurum.generator import generate_reference_workbooks
from aurum.importer import import_paths


@pytest.fixture
def reference_dir(tmp_path: Path) -> Path:
    out = tmp_path / "reference"
    generate_reference_workbooks(out)
    return out


@pytest.fixture
def engine(tmp_path: Path):
    engine = create_db_engine(tmp_path / "test.sqlite")
    yield engine
    engine.dispose()


@pytest.fixture
def imported(engine, reference_dir):
    """Database with the three reference workbooks imported once."""
    import_paths(engine, [reference_dir], operator="test")
    return engine
