# SPDX-License-Identifier: AGPL-3.0-only
"""The seams between the roles (docs/architecture.md): only the forge's module names Forgejo and only the board's
names Multica, every role offers the same small set, and AgentHost refuses to start without any role's settings."""
import ast
import io
import os
import re
import subprocess
import sys
import tokenize
from pathlib import Path

import pytest

ROOKERY = Path(__file__).resolve().parents[1]
PACKAGE = ROOKERY / "agenthost"
OWNER = {"forgejo": "forge.py", "multica": "board.py"}  # a service, and the one module that may name it
EXEMPT = {"config.py"}  # every setting is read there, by its name in .env
QUOTED = re.compile(r'"[^"\n]*"|(?<!\w)\'[^\'\n]*\'(?!\w)|`[^`\n]*`')  # not an apostrophe (an agent's)
CONTRACT = ("CREDENTIAL", "SOURCES", "enroll", "agent_env", "summary", "retire", "archive")


def said(path: Path) -> list[tuple[int, str]]:
    """What a module says as code: every name in it (variables, attributes, functions, classes, arguments, imports),
    its comments and its docstrings, with anything quoted in a comment or docstring taken out (a state key or a wire
    name, which are data). Its other strings are data too, and left out: text the UI or an error shows (the goldens
    hold that still), state keys, step names and the names on the wire. The package's own docstring is the audit
    documentation, and is left out as docs are."""
    src = path.read_text()
    tree = ast.parse(src)
    out = []
    for node in ast.walk(tree):
        for name in (getattr(node, "id", None), getattr(node, "attr", None), getattr(node, "arg", None),
                     getattr(node, "asname", None), getattr(node, "module", None)):
            if isinstance(name, str):
                out.append((getattr(node, "lineno", 0), name))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.append((node.lineno, node.name))
        if isinstance(node, ast.alias):
            out.append((getattr(node, "lineno", 0), node.name))
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            out += [(node.lineno, n) for n in node.names]
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            doc = ast.get_docstring(node, clean=False)
            if doc and not (isinstance(node, ast.Module) and path.name == "__init__.py" and path.parent == PACKAGE):
                out.append((node.body[0].lineno, QUOTED.sub("", doc)))
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.COMMENT:
            out.append((tok.start[0], QUOTED.sub("", tok.string)))
    return out


def modules() -> list[Path]:
    return sorted(p for p in PACKAGE.rglob("*.py") if p.name not in EXEMPT and "__pycache__" not in p.parts)


@pytest.mark.parametrize("service", sorted(OWNER))
def test_only_its_role_names_a_service(service):
    """A module that isn't the service's role reaches it through the role (forge.enroll, board.claimed_tasks), and
    says what it does in the roles' words: the forge, the board."""
    found = [f"{p.relative_to(ROOKERY)}:{line}: {text.strip()[:100]}" for p in modules() if p.name != OWNER[service]
             for line, text in said(p) if service in text.lower()]
    assert found == [], "\n".join(found)


def test_the_check_finds_a_mention(tmp_path):
    """The check sees names, comments and docstrings, and only those: a quoted name and plain text are data."""
    p = tmp_path / "m.py"
    p.write_text('"""Reads the forge."""\nimport x\n\n\ndef f(a):\n    """It calls `forgejo_x`."""\n'
                 '    return a["forgejo"] + "Forgejo user"  # see "multica"\n\n\n'
                 'def g():\n    return x.forgejo_pages()  # the agent\'s Multica, and \'its\'\n')
    assert [(line, t.strip()) for line, t in said(p) if "forgejo" in t.lower() or "multica" in t.lower()] \
        == [(11, "forgejo_pages"), (11, "# the agent's Multica, and")]


def test_every_role_offers_the_same_set():
    from agenthost import board, forge, gateway
    from agenthost.setup import ROLES
    assert set(ROLES) == {forge, gateway, board}
    for role in ROLES:
        missing = [k for k in CONTRACT if not hasattr(role, k)]
        assert missing == [], f"{role.__name__} has no {', '.join(missing)}"
        key, what = role.CREDENTIAL
        assert isinstance(key, str) and isinstance(what, str)


def test_every_role_is_required():
    """AgentHost refuses to start without any role's settings, and names every one that is missing."""
    from agenthost import config
    env = {k: v for k, v in os.environ.items() if k not in config.REQUIRED}
    env |= {"AGENTHOST_TOKEN": "t" * 32, "PYTHONPATH": str(ROOKERY), "FORGEJO_URL": "http://forgejo",
            "MULTICA_TOKEN": "mul-token"}
    r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                        "import agenthost.config", str(ROOKERY)], env=env, capture_output=True, text=True, cwd=ROOKERY)
    assert r.returncode == 1, r.stderr
    missing = [k for k in config.REQUIRED if k not in ("FORGEJO_URL", "MULTICA_TOKEN", "FORGEJO_DREAMS_ORG")]
    assert r.stderr.strip() == ("AgentHost needs every one of its services set up, and these are not set: "
                                + ", ".join(missing))
