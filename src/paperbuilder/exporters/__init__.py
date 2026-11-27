"""Exporters: write a finished build (run folder) in another project's format.

An exporter is a class with a `name`, a one-line `help`, and `export(run_dir, out, **options) -> dict` (a short
summary for the command line). Exporters are plugins, registered under the entry point group
"paperbuilder.exporters" (pyproject.toml), the same way ops are registered under "paperbuilder.ops".

    paperbuilder export runs/caching-demo --to thesis-seed --out /tmp/data
"""
from __future__ import annotations

from functools import cache
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any, ClassVar

GROUP = "paperbuilder.exporters"


class Exporter:
    name: ClassVar[str] = ""
    help: ClassVar[str] = ""

    def export(self, run_dir: Path, out: Path, **options: Any) -> dict[str, Any]:
        raise NotImplementedError


@cache
def registry() -> dict[str, Exporter]:
    """Every exporter of the entry point group "paperbuilder.exporters", by name (the first one of a name wins)."""
    out: dict[str, Exporter] = {}
    for ep in entry_points(group=GROUP):
        ex = ep.load()()
        out.setdefault(ex.name, ex)
    return out
