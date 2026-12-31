# SPDX-License-Identifier: AGPL-3.0-only
"""What the Rookery shares with the rest of Northworld: the provider table's loader
(`table`, providers/table.py) and the name rules (`rules`, providers/rules.py).

Both live in the repository's providers/, next to rookery/, and the image keeps that
layout (/app/providers, /app/rookery), as it does for theme/. They are loaded by path,
as the wizard's checks load them, so each is one module wherever it is used.
"""
import importlib.util
import sys
from pathlib import Path

PROVIDERS_DIR = Path(__file__).resolve().parents[2] / "providers"


def _load(name: str):
    key = f"northworld_{name}"
    if key not in sys.modules:
        spec = importlib.util.spec_from_file_location(key, PROVIDERS_DIR / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[key] = mod
        spec.loader.exec_module(mod)
    return sys.modules[key]


rules = _load("rules")
table = _load("table")
