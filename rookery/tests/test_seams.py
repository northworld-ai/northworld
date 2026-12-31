# SPDX-License-Identifier: AGPL-3.0-only
"""The seams between the roles (docs/architecture.md): only the forge's module names Forgejo and only the board's
names Multica, every role offers the same small set, AgentHost refuses to start without any role's settings, and
each of its modules imports on its own."""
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
OWNER = {"forgejo": PACKAGE / "forge.py", "multica": PACKAGE / "board.py"}  # a service, and the one module naming it
EXEMPT = {PACKAGE / "config.py"}  # every setting is read there, by its name in .env
LOOKUPS = {"getattr", "hasattr", "setattr", "delattr"}  # a string there is a name in code
NAMESPACES = {"globals", "vars", "locals"}
QUOTED = re.compile(r'"[^"\n]*"|(?<!\w)\'[^\'\n]*\'(?!\w)|`[^`\n]*`')  # not an apostrophe (an agent's)
CONTRACT = ("CREDENTIAL", "SOURCES", "enroll", "agent_env", "summary", "retire", "archive")


def said(path: Path) -> list[tuple[int, str]]:
    """What a module says as code: every name in it (variables, attributes, functions, classes, arguments, imports),
    every string it decides by (one side of a comparison, a name looked up with getattr() or in globals()), its
    comments and its docstrings, with anything quoted in a comment or docstring taken out (a state key or a wire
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
        decided = []
        if isinstance(node, ast.Compare):
            decided = [node.left, *node.comparators]
            decided += [e for x in decided if isinstance(x, (ast.Tuple, ast.List, ast.Set)) for e in x.elts]
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in LOOKUPS:
            decided = node.args[1:2]
        elif isinstance(node, ast.Subscript) and isinstance(node.value, ast.Call) \
                and isinstance(node.value.func, ast.Name) and node.value.func.id in NAMESPACES:
            decided = [node.slice]
        out += [(x.lineno, x.value) for x in decided if isinstance(x, ast.Constant) and isinstance(x.value, str)]
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            doc = ast.get_docstring(node, clean=False)
            if doc and not (isinstance(node, ast.Module) and path == PACKAGE / "__init__.py"):
                out.append((node.body[0].lineno, QUOTED.sub("", doc)))
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.COMMENT:
            out.append((tok.start[0], QUOTED.sub("", tok.string)))
    return out


def modules() -> list[Path]:
    return sorted(p for p in PACKAGE.rglob("*.py") if p not in EXEMPT and "__pycache__" not in p.parts)


@pytest.mark.parametrize("service", sorted(OWNER))
def test_only_its_role_names_a_service(service):
    """A module that isn't the service's role reaches it through the role (forge.enroll, board.claimed_tasks), and
    says what it does in the roles' words: the forge, the board."""
    found = [f"{p.relative_to(ROOKERY)}:{line}: {text.strip()[:100]}" for p in modules() if p != OWNER[service]
             for line, text in said(p) if service in text.lower()]
    assert found == [], "\n".join(found)


def test_the_check_finds_a_mention(tmp_path):
    """The check sees names, strings code decides by, comments and docstrings; a quoted name in prose and the text a
    module shows are data."""
    p = tmp_path / "m.py"
    p.write_text('"""Reads the forge."""\nimport x\n\n\ndef f(a):\n    """It calls `forgejo_x`."""\n'
                 '    return a["forgejo"] + "Forgejo user"  # see "multica"\n\n\n'
                 'def g(k):\n    if k in ("wuji", "multica") or k == "forgejo":\n'
                 '        return getattr(x, "forgejo_retire"), globals()["multica_revoke"]\n'
                 '    return x.forgejo_pages()  # the agent\'s Multica, and \'its\'\n')
    assert sorted((line, t.strip()) for line, t in said(p) if "forgejo" in t.lower() or "multica" in t.lower()) \
        == [(11, "forgejo"), (11, "multica"), (12, "forgejo_retire"), (12, "multica_revoke"),
            (13, "# the agent's Multica, and"), (13, "forgejo_pages")]


def test_every_role_offers_the_same_set():
    from agenthost import board, forge, gateway
    from agenthost.setup import ROLES
    assert set(ROLES) == {forge, gateway, board}
    for role in ROLES:
        missing = [k for k in CONTRACT if not hasattr(role, k)]
        assert missing == [], f"{role.__name__} has no {', '.join(missing)}"
        key, what = role.CREDENTIAL
        assert isinstance(key, str) and isinstance(what, str)


def listed(path: Path, keys: set[str]) -> list[tuple[int, list[str]]]:
    """Every tuple, list or set in a module's code that lists two or more of `keys` by hand, with its line. A dict
    is a record or a table by name (a new agent's record; the snapshot's sources, two of which share their names
    with the credentials), not a list to go through."""
    out = []
    for node in ast.walk(ast.parse(path.read_text())):
        if not isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            continue
        found = sorted({e.value for e in node.elts if isinstance(e, ast.Constant) and e.value in keys})
        if len(found) > 1:
            out.append((node.lineno, found))
    return out


def test_only_the_roles_name_their_credentials():
    """Which credentials an agent holds is each role's CREDENTIAL, read through setup.CREDENTIALS (redaction and
    delete): no module lists their keys by hand, where a new role's would be missed."""
    from agenthost.setup import CREDENTIALS, ROLES
    assert CREDENTIALS == tuple(role.CREDENTIAL[0] for role in ROLES)
    keys = set(CREDENTIALS)
    found = [f"{p.relative_to(ROOKERY)}:{line}: {', '.join(ks)}" for p in sorted(PACKAGE.rglob("*.py"))
             if "__pycache__" not in p.parts for line, ks in listed(p, keys)]
    assert found == [], "\n".join(found)


def test_the_check_finds_a_list_of_credentials(tmp_path):
    """The check sees a tuple, list or set of two or more keys; a dict, one key, and keys looked up are not lists."""
    p = tmp_path / "m.py"
    p.write_text('A = ("forgejo", "wuji", "multica")\nB = [k for k in ["wuji", "x"]]\n'
                 'C = {"multica": 1, "forgejo": 2}\nD = {"forgejo", "wuji"}\nE = a["forgejo"], a["multica"]\n')
    assert listed(p, {"forgejo", "wuji", "multica"}) == [(1, ["forgejo", "multica", "wuji"]), (4, ["forgejo", "wuji"])]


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


MODULES = sorted(".".join(p.relative_to(ROOKERY).with_suffix("").parts).removesuffix(".__init__")
                 for p in PACKAGE.rglob("*.py"))


@pytest.mark.parametrize("module", MODULES)
def test_each_module_imports_on_its_own(module):
    """Each module imports first, alone, in a fresh Python (a tool or a test may start anywhere, not only at app.py,
    as uvicorn does): no import cycle breaks it. Importing needs no Docker daemon, so the client is a stand-in."""
    r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                        "from unittest import mock; import docker, importlib; docker.from_env = mock.MagicMock; "
                        "importlib.import_module(sys.argv[2])", str(ROOKERY), module],
                       env=os.environ, capture_output=True, text=True, cwd=ROOKERY)
    assert r.returncode == 0, r.stderr
