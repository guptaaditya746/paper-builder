"""The world's schema: kinds, their fields, and what one result is about.

A schema comes from a ready-made base (schemas/<name>.yaml) plus what the input file adds. This module only reads
and merges; lint.py reports problems in plain words.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

SCHEMAS = Path(__file__).resolve().parent / "schemas"
BASIC_TYPES = ("text", "number", "count", "fraction", "year")
NUMERIC = ("number", "count", "fraction", "year")
BUILTIN_KINDS: dict[str, dict[str, Any]] = {
    "paper": {"fields": {"year": "year", "venue": "text"}},
    "study": {"fields": {"year": "year", "paper": "paper", "runs": {"type": "count", "range": [1, 100]}}},
}
WITHOUT = "without"          # built-in result field: a component left out (ablation)


# ------------------------------------------------------------------ YAML
class _Loader(yaml.SafeLoader):
    """SafeLoader that reads 1e5 as a number and refuses repeated keys."""


_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:float",
    re.compile(r"^[-+]?(?:\d[\d_]*(?:\.\d*)?|\.\d+)[eE][-+]?\d+$"), list("-+0123456789."))


class RepeatedKey(ValueError):
    pass


def _mapping(loader: _Loader, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
    seen: set[Any] = set()
    for k, _ in node.value:
        key = loader.construct_object(k, deep=deep)
        if key in seen:
            raise RepeatedKey(f"line {k.start_mark.line + 1}: the key {key!r} appears twice in the same block")
        seen.add(key)
    return loader.construct_mapping(node, deep=deep)


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


class Written(float):
    """A number as the user wrote it: equal to the float, and keeping its text, so 18.50 keeps 2 decimals.
    The precision the user writes is the precision papers report and gold uses (facts.decimals_of)."""
    text: str

    def __new__(cls, value: float, text: str) -> Written:
        x = super().__new__(cls, value)
        x.text = text
        return x

    def __reduce__(self):                       # copy and deepcopy keep the text
        return (Written, (float(self), self.text))


def _float(loader: _Loader, node: yaml.ScalarNode) -> float:
    v = yaml.SafeLoader.construct_yaml_float(loader, node)
    text = str(node.value).replace("_", "")
    return Written(v, text) if math.isfinite(v) else v


_Loader.add_constructor("tag:yaml.org,2002:float", _float)


def read_yaml(text: str) -> Any:
    return yaml.load(text, Loader=_Loader)


# ------------------------------------------------------------------ schema objects
@dataclass
class Field:
    type: str                                  # a basic type, "choice", or "ref"
    range: tuple[float, float] | None = None
    choices: list[str] = field(default_factory=list)
    ref: str | None = None                     # kind name, for references


@dataclass
class Schema:
    kinds: dict[str, dict[str, Field]]
    result_about: list[str]
    measure_kind: str | None
    entities: dict[str, dict[str, dict[str, Any]]]      # kind -> name -> fields
    base: str | None = None


def bases() -> list[str]:
    return sorted(p.stem for p in SCHEMAS.glob("*.yaml") if not p.stem.endswith(".names"))   # name pools are not schemas


def read_base(name: str) -> dict[str, Any]:
    return read_yaml((SCHEMAS / f"{name}.yaml").read_text(encoding="utf-8")) or {}


def is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def entity_name(e: Any) -> str | None:
    if isinstance(e, dict):
        n = e.get("name")
        return str(n) if n is not None else None
    if isinstance(e, (str, int, float)) and not isinstance(e, bool):
        return str(e)
    return None
