# SPDX-License-Identifier: AGPL-3.0-only
"""The harness list: from Northworld's provider table, or built in. No Docker needed."""
import os
import re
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


def test_unset_gives_the_builtin_harnesses():
    h = hz.load("")
    assert list(h) == ["claude", "opencode"]
    assert h["claude"]["model"] == "claude-sonnet-5-5" and h["opencode"]["model"] == "wuji/glm-5.3"
    assert "CLAUDE_CODE_OAUTH_TOKEN" in h["claude"]["needs"]
    h["claude"]["model"] = "changed"
    assert hz.load("")["claude"]["model"] == "claude-sonnet-5-5", "callers get copies"


def test_table_gives_its_harnesses_in_provider_order(tmp_path):
    h = hz.load(write(tmp_path, only("ollama-key", "claude-login")))
    assert list(h) == ["opencode", "claude", "codex"], "the order the providers enable them; unused last"
    claude, login = REAL["harness"]["claude"], REAL["provider"]["claude-login"]
    assert h["claude"] == {"title": claude["title"], "provider": claude["multica_provider"], "model": claude["model"],
                           "needs": f"the {login['prompt']} ({login['secret']}) in .env"}
    assert h["codex"]["needs"] == "a provider that enables it"


def test_missing_file_falls_back_and_says_so(tmp_path, caplog):
    with caplog.at_level("WARNING", logger="agenthost"):
        h = hz.load(str(tmp_path / "nope.toml"))
    assert list(h) == ["claude", "opencode"]
    assert "not found" in caplog.text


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
    assert hz.load_providers("") == [] and hz.load_providers(str(tmp_path / "nope.toml")) == []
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
