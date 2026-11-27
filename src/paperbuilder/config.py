"""config.yaml: model endpoints per role and local paths. Phase 1 holds only what the copied modules need; the
roles (writer, verifier, reader) arrive with the model layer."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

CONFIG = Path("config.yaml")   # looked up in the folder the command runs from


def load(path: str | Path = CONFIG) -> dict[str, Any]:
    p = Path(path)
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.is_file() else {}


def env_file(path: str | Path = CONFIG) -> Path:
    """The .env file holding API keys such as OPENALEX_API_KEY: config.yaml's env_file, else .env beside it."""
    return Path(path).resolve().parent / load(path).get("env_file", ".env")
