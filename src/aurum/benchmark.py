"""Measure an import, honestly: fresh database, wall-clock time, environment recorded.

The measurement only describes the machine and data set it ran on. It is not a promise
about another machine, another disk or another kind of workbook.
"""

import os
import platform
import sys
import tempfile
import time
import tracemalloc
from dataclasses import dataclass
from pathlib import Path

import openpyxl
import sqlalchemy
from sqlalchemy import func, select

from aurum import db
from aurum.db import create_db_engine
from aurum.importer import import_paths
from aurum.provenance import check_report_against_files, reconcile_files


@dataclass(frozen=True)
class BenchmarkRun:
    files: int
    rows: int
    seconds: float
    peak_python_mb: float | None  # Python allocations only (tracemalloc), when measured
    outcomes: dict[str, int]
    checks_ok: bool


def run_benchmark(folder: Path, repeat: int = 1, memory: bool = False) -> list[BenchmarkRun]:
    """Import `folder` into a brand-new temporary database, `repeat` times."""
    runs = []
    for _ in range(repeat):
        with tempfile.TemporaryDirectory(prefix="aurum-bench-") as tmp:
            engine = create_db_engine(Path(tmp) / "bench.sqlite")
            try:
                runs.append(_one_run(engine, folder, memory))
            finally:
                engine.dispose()
    return runs


def _one_run(engine, folder: Path, memory: bool) -> BenchmarkRun:
    if memory:
        tracemalloc.start()
    start = time.perf_counter()
    result = import_paths(engine, [folder], operator="benchmark")
    seconds = time.perf_counter() - start
    peak = None
    if memory:
        peak = tracemalloc.get_traced_memory()[1] / 1024 / 1024
        tracemalloc.stop()
    outcomes: dict[str, int] = {}
    for item in result.files:
        outcomes[item.outcome.value] = outcomes.get(item.outcome.value, 0) + 1
    with engine.connect() as conn:
        rows = conn.execute(select(func.count()).select_from(db.expense_row)).scalar()
        checks_ok = all(r.check != "MISMATCH" for r in reconcile_files(conn)) and all(
            c.ok for c in check_report_against_files(conn)
        )
    all_imported = outcomes.get("imported", 0) == len(result.files)
    return BenchmarkRun(
        len(result.files), rows, seconds, peak, outcomes, checks_ok and all_imported
    )


def environment() -> dict[str, str]:
    return {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "processor": platform.processor() or platform.machine(),
        "cpu_count": str(os.cpu_count()),
        "openpyxl": openpyxl.__version__,
        "sqlalchemy": sqlalchemy.__version__,
    }
