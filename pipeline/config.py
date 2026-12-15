"""Loads pilot settings and locates the private data directory.

Private data (the database, reports, downloads) lives OUTSIDE the repo, in
the directory named by BIG34_DATA_DIR. The code refuses to use a data
directory inside the git checkout.
"""
from __future__ import annotations

import os
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / "config" / "pilot.toml"


def load_config(path: Path = CONFIG_PATH) -> dict:
    with open(path, "rb") as fh:
        return tomllib.load(fh)


def data_dir() -> Path:
    raw = os.environ.get("BIG34_DATA_DIR")
    if not raw:
        raise RuntimeError("Set BIG34_DATA_DIR to a private folder outside the repo.")
    path = Path(raw).expanduser().resolve()
    if path == REPO_ROOT or REPO_ROOT in path.parents:
        raise RuntimeError("BIG34_DATA_DIR must be outside the git repo.")
    path.mkdir(parents=True, exist_ok=True)
    return path


def secret(name: str) -> str | None:
    """Read an API key from the environment. Never logged, never stored."""
    return os.environ.get(name) or None
