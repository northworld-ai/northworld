# SPDX-License-Identifier: AGPL-3.0-only
"""The harness list: from Northworld's provider table, or built in. No Docker needed."""
import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("AGENTHOST_TOKEN", "t" * 32)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agenthost import harnesses as hz  # noqa: E402

TABLE = """
schema = 1

[harness.claude]
title = "Claude Code"
multica_provider = "claude"
model = "claude-sonnet-5-5"

[harness.opencode]
title = "OpenCode"
multica_provider = "opencode"
model = "wuji/glm-5.3"

[harness.codex]
title = "Codex"
multica_provider = "codex"
model = "gpt-5.2"

[provider.ollama-key]
title = "Ollama Cloud key"
harness = "opencode"
secret = "OLLAMA_API_KEY"
prompt = "Ollama Cloud key"
held_by = "gateway"

[provider.claude-login]
title = "Claude Code login"
harness = "claude"
secret = "CLAUDE_CODE_OAUTH_TOKEN"
prompt = "Claude Code login"
held_by = "agent"
"""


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
    h = hz.load(write(tmp_path, TABLE))
    assert list(h) == ["opencode", "claude", "codex"], "the order the providers enable them; unused last"
    assert h["claude"] == {"title": "Claude Code", "provider": "claude", "model": "claude-sonnet-5-5",
                           "needs": "the Claude Code login (CLAUDE_CODE_OAUTH_TOKEN) in .env"}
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
    with pytest.raises(hz.TableError) as e:
        hz.load(write(tmp_path, text))
    assert why in str(e.value)


def test_providers_for_the_heartbeat(tmp_path):
    assert hz.load_providers("") == [] and hz.load_providers(str(tmp_path / "nope.toml")) == []
    assert hz.load_providers(write(tmp_path, TABLE)) == [
        {"name": "ollama-key", "title": "Ollama Cloud key", "held_by": "gateway"},
        {"name": "claude-login", "title": "Claude Code login", "held_by": "agent"}]
    with pytest.raises(hz.TableError, match="held_by"):
        hz.load_providers(write(tmp_path, TABLE.replace('held_by = "agent"', 'held_by = "everyone"')))
    with pytest.raises(hz.TableError):
        hz.load_providers(write(tmp_path, "schema = 1\n"))
