"""Runtime settings, read from environment variables only (no secrets needed)."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DEFAULT_DB_PATH = "var/aurum.sqlite"
DEFAULT_DATA_DIR = "data/reference"
DEFAULT_OPERATOR = "local-user"


@dataclass(frozen=True)
class Settings:
    db_path: Path
    data_dir: Path
    operator: str


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    """Build settings from environment variables, with safe local defaults."""
    env = os.environ if environ is None else environ
    return Settings(
        db_path=Path(env.get("AURUM_DB_PATH", DEFAULT_DB_PATH)),
        data_dir=Path(env.get("AURUM_DATA_DIR", DEFAULT_DATA_DIR)),
        operator=env.get("AURUM_OPERATOR", DEFAULT_OPERATOR),
    )
