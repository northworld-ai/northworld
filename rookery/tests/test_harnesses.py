# SPDX-License-Identifier: AGPL-3.0-only
"""The harness list: from Northworld's provider table, which is required. No Docker needed."""
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

os.environ.setdefault("AGENTHOST_TOKEN", "t" * 32)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agenthost import harnesses as hz  # noqa: E402

# Northworld's provider table, the one it ships.
TABLE_FILE = Path(__file__).resolve().parents[2] / "providers" / "providers.toml"
TABLE = TABLE_FILE.read_text(encoding="utf-8")
REAL = tomllib.loads(TABLE)


def only(*providers) -> str:
    """The table with these providers only, in this order (its harnesses all kept)."""
    head, *sections = re.split(r"(?m)^(?=\[)", TABLE)
    named = {s[1:s.index("]")]: s for s in sections}
    return head + "".join(s for k, s in named.items() if k.startswith("harness.")) + \
        "".join(named[f"provider.{p}"] for p in providers)


def write(tmp_path, text):
    f = tmp_path / "providers.toml"
    f.write_text(text)
    return str(f)


def test_there_is_no_built_in_list():
    """Every harness comes from the table: without one there is nothing to fall back on."""
    assert not hasattr(hz, "BUILTIN")
    with pytest.raises(hz.TableError, match="AGENTHOST_PROVIDERS_FILE is not set"):
        hz.load("")
    with pytest.raises(hz.TableError, match="AGENTHOST_PROVIDERS_FILE is not set"):
        hz.load_providers("")


def test_table_gives_its_harnesses_in_provider_order(tmp_path):
    h = hz.load(write(tmp_path, only("ollama-key", "claude-login")))
    assert list(h) == ["opencode", "claude", "codex"], "the order the providers enable them; unused last"
    claude, login = REAL["harness"]["claude"], REAL["provider"]["claude-login"]
    assert h["claude"] == {"title": claude["title"], "provider": claude["multica_provider"], "model": claude["model"],
                           "needs": f"the {login['prompt']} ({login['secret']}) in .env"}
    assert h["codex"]["needs"] == "a provider that enables it"


def test_a_missing_file_fails_loudly(tmp_path):
    for f in (tmp_path / "nope.toml", tmp_path):  # no file there, or a directory
        with pytest.raises(hz.TableError, match=f"{re.escape(str(f))} .*is missing"):
            hz.load(str(f))
        with pytest.raises(hz.TableError, match="is missing"):
            hz.load_providers(str(f))


@pytest.mark.parametrize("text, why", [
    ("not = [toml", "providers.toml"),
    (TABLE.replace("schema = 1", "schema = 2"), "schema"),
    ("schema = 1\n", "no [harness.NAME]"),
    (TABLE.replace('multica_provider = "codex"\n', ""), "multica_provider must be text"),
    (TABLE.replace('harness = "opencode"', 'harness = "gemini"'), "has no [harness.NAME]"),
    (TABLE.replace('prompt = "Ollama Cloud key"\n', ""), "secret and prompt"),
])
def test_an_unusable_table_fails_loudly(tmp_path, text, why):
    assert text != TABLE, "the table no longer has the line this case changes"
    with pytest.raises(hz.TableError) as e:
        hz.load(write(tmp_path, text))
    assert why in str(e.value)


def test_providers_for_the_heartbeat(tmp_path):
    assert hz.load_providers(write(tmp_path, only("ollama-key", "claude-login"))) == [
        {"name": k, "title": REAL["provider"][k]["title"], "held_by": REAL["provider"][k]["held_by"]}
        for k in ("ollama-key", "claude-login")]
    with pytest.raises(hz.TableError, match="held_by"):
        hz.load_providers(write(tmp_path, TABLE.replace('held_by = "agent"', 'held_by = "everyone"')))
    with pytest.raises(hz.TableError):
        hz.load_providers(write(tmp_path, "schema = 1\n"))


def test_the_rookery_reads_leniently(tmp_path):
    """Northworld's loader in its lenient mode: keys the Rookery doesn't use, and text the shell's reader
    wouldn't take, are fine here; providers.py check is where the table is held to its full rules."""
    text = TABLE.replace('title = "OpenCode"', 'title = """OpenCode"""\nextra = 4')
    assert text != TABLE
    assert hz.load(write(tmp_path, text))["opencode"]["title"] == "OpenCode"
    assert [p["name"] for p in hz.load_providers(write(tmp_path, text))] == list(REAL["provider"])


ROOKERY = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("table, why", [
    (None, "AGENTHOST_PROVIDERS_FILE is not set"),
    ("nope.toml", "nope.toml (AGENTHOST_PROVIDERS_FILE) is missing"),
    ("schema = 1\n", "no [harness.NAME] sections"),
    (TABLE.replace('held_by = "agent"', 'held_by = "everyone"'), "held_by is gateway or agent"),
])
def test_agenthost_refuses_to_start_without_a_usable_table(tmp_path, table, why):
    """AgentHost itself, started without a usable table: it stops at once and says why (no traceback)."""
    env = {k: v for k, v in os.environ.items() if k != "AGENTHOST_PROVIDERS_FILE"}
    if table is not None:
        env["AGENTHOST_PROVIDERS_FILE"] = str(tmp_path / "nope.toml") if table == "nope.toml" else write(tmp_path, table)
    r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                        "import agenthost.config", str(ROOKERY)], env=env, capture_output=True, text=True, cwd=ROOKERY)
    assert r.returncode == 1, r.stderr
    assert r.stderr.startswith("AgentHost needs a usable provider table: ") and why in r.stderr, r.stderr
    assert "Traceback" not in r.stderr
