# SPDX-License-Identifier: AGPL-3.0-only
"""The harness list: from Northworld's provider table, which is required. No Docker needed."""
import json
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
    (TABLE.replace('"CLAUDE_CODE_OAUTH_TOKEN"', '"FORGEJO_ADMIN_TOKEN"'), "a name Northworld or an agent's environment"),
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


def test_secrets_say_which_secret_enables_which_harness_and_who_holds_it(tmp_path):
    assert hz.load_secrets(write(tmp_path, only("ollama-key", "claude-login"))) == [
        {"name": k, "harness": REAL["provider"][k]["harness"], "secret": REAL["provider"][k]["secret"],
         "held_by": REAL["provider"][k]["held_by"]} for k in ("ollama-key", "claude-login")]


@pytest.mark.parametrize("secret", ["FORGEJO_ADMIN_TOKEN", "WUJI_ADMIN_TOKEN", "MULTICA_TOKEN", "AGENTHOST_TOKEN",
                                    "PATH", "CLAUDE_LOGIN", "lower_TOKEN"])
def test_an_agent_held_secret_cant_name_what_the_rookery_must_not_hand_over(tmp_path, secret):
    """The Rookery gives an agent-held secret to agents by the name the table gives, so that name is held to the
    table's strict rules: never one of AgentHost's own credentials (its tokens are in the same environment), a
    variable an agent's environment is built from, or a name that doesn't look like a credential."""
    text = TABLE.replace('secret = "CLAUDE_CODE_OAUTH_TOKEN"', f'secret = "{secret}"')
    assert text != TABLE
    with pytest.raises(hz.TableError, match=f"provider.claude-login: secret '?{secret}"):
        hz.load_secrets(write(tmp_path, text))
    # A gateway-held secret is never in this service's environment (wuji holds it), so it isn't held to them here.
    gw = TABLE.replace('secret = "OLLAMA_API_KEY"', f'secret = "{secret}"')
    assert [p["secret"] for p in hz.load_secrets(write(tmp_path, gw)) if p["name"] == "ollama-key"] == [secret]


# A provider that isn't in the table Northworld ships: a second agent-held secret, for Codex (as a ChatGPT login
# would be, PRAX-110). Nothing in the Rookery names it.
NEW_PROVIDER = '''
[provider.chatgpt-login]
title = "ChatGPT login"
harness = "codex"
secret = "CHATGPT_LOGIN_TOKEN"
held_by = "agent"
prompt = "ChatGPT login"
'''
NEW_AGENT_HELD = r'''
import json, sys
from unittest import mock
import docker
sys.path.insert(0, sys.argv[1])
with mock.patch.object(docker, "from_env", lambda: mock.MagicMock()):
    from agenthost import app, config, setup, state
for n, h in (("cx", "codex"), ("cl", "claude"), ("oc", "opencode")):
    state.state[n] = {"spec": {"env": {}, "harness": h, "model": "m"}, "secrets": {}, "forgejo": None,
                      "multica": None, "wuji": {"id": "w-" + n, "token": "wuji-" + n}}
try:
    state.Spec(name="x", secrets={"CHATGPT_LOGIN_TOKEN": "mine"})
    refused = False
except ValueError:
    refused = True
print(json.dumps({"env": {n: setup.container_env(n) for n in ("cx", "cl", "oc")}, "refused": refused,
                  "redacted": state.redact("chatgpt-login-value", state.state["oc"]),
                  "ready": {h: v["ready"]() for h, v in config.HARNESSES.items()}}))
'''


@pytest.mark.parametrize("login", ["chatgpt-login-value", ""])
def test_a_new_agent_held_provider_reaches_the_agents_whose_harness_uses_it(tmp_path, login):
    """A new agent-held provider is a table entry only: AgentHost, started with it in its table and its secret in its
    environment, gives that secret by name to every agent whose harness it enables and to no other, refuses it as
    an agent's own variable, and redacts it as its own credential. Unset, it is given to nobody."""
    env = {**{k: v for k, v in os.environ.items() if not k.startswith(("AGENTHOST_", "CLAUDE_", "CHATGPT_"))},
           "AGENTHOST_TOKEN": "t" * 32, "AGENTHOST_PREFIX": "ahtest", "AGENTHOST_STATE": str(tmp_path / "agents.json"),
           "AGENTHOST_PROVIDERS_FILE": write(tmp_path, TABLE + NEW_PROVIDER),
           "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-login", "CHATGPT_LOGIN_TOKEN": login,
           **{k: "x" for k in ("FORGEJO_URL", "FORGEJO_ADMIN_TOKEN", "FORGEJO_DREAMS_ORG", "FORGEJO_DREAMS_TOKEN",
                               "MULTICA_SERVER_URL", "MULTICA_TOKEN", "MULTICA_WORKSPACE", "WUJI_ADMIN_TOKEN")},
           "FORGEJO_TEAM": "org/team", "WUJI_URL": "http://wuji"}
    r = subprocess.run([sys.executable, "-I", "-c", NEW_AGENT_HELD, str(ROOKERY)], env=env, capture_output=True,
                       text=True, cwd=tmp_path, timeout=120)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    cx, cl, oc = (got["env"][n] for n in ("cx", "cl", "oc"))
    if login:
        assert cx["CHATGPT_LOGIN_TOKEN"] == login, "the harness it enables gets it"
        assert got["redacted"] == "[REDACTED]", "it is AgentHost's to redact, whichever agent's text holds it"
    else:
        assert "CHATGPT_LOGIN_TOKEN" not in cx, "unset: nobody gets an empty one"
    assert "CHATGPT_LOGIN_TOKEN" not in cl and "CHATGPT_LOGIN_TOKEN" not in oc, "no other harness gets it"
    assert cl["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-login", "the Claude login is one such secret, for Claude Code"
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in cx and "CLAUDE_CODE_OAUTH_TOKEN" not in oc
    assert got["refused"], "an agent's own secrets may not set it: AgentHost does"
    # AGENTHOST_HARNESSES unset: Codex has a gateway-held provider too (the OpenAI key, in wuji), so it is ready
    # with or without the login; Claude Code has only its login, which is set.
    assert got["ready"] == {"claude": True, "opencode": True, "codex": True}
