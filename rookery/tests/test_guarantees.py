# SPDX-License-Identifier: AGPL-3.0-only
"""The guarantees in agenthost's docstring (agenthost/__init__.py) each name the module:function that enforces them.
Those names must stay true: every one exists, and every guarantee names at least one."""
import importlib
import re

import fakes  # noqa: F401 (imports agenthost the way every test does: the test environment, no Docker daemon)
import agenthost

ENFORCER = re.compile(r"`([a-z][a-z_.]*):([A-Za-z_][A-Za-z0-9_]*)`")


def guarantees() -> list[str]:
    """Each bullet of the docstring's guarantee list, as one string."""
    head = agenthost.__doc__.split("\nThe modules,")[0]
    return [b for b in re.split(r"\n  \* ", head)[1:]]


def test_every_guarantee_names_where_it_is_enforced():
    found = guarantees()
    assert len(found) == 15
    for g in found:
        assert "Enforced in " in g and ENFORCER.search(g.split("Enforced in ", 1)[1]), g[:80]


def test_every_function_a_guarantee_names_exists():
    named = ENFORCER.findall(agenthost.__doc__)
    assert len(named) > 30
    for module, name in named:
        m = importlib.import_module(f"agenthost.{module}")
        assert hasattr(m, name), f"{module}:{name} is named in agenthost's guarantees, and {module}.py has no {name}"
        assert getattr(getattr(m, name), "__module__", m.__name__) == m.__name__, \
            f"{module}:{name} is defined in {getattr(m, name).__module__}, not {m.__name__}: name that module"
