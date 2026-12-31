# SPDX-License-Identifier: AGPL-3.0-only
"""agenthost/images/entrypoint.sh, run for real with `sleep` and `curl` stubbed. No Docker needed."""
import json
from pathlib import Path

import pytest


def run_entrypoint(home: Path, **env) -> str:
    """Run the real entrypoint.sh up to its final exec, with `sleep` stubbed out."""
    import shutil
    import subprocess
    if not shutil.which("ssh-keygen"):
        pytest.skip("ssh-keygen not installed")
    stub = home.parent / "bin"
    stub.mkdir(exist_ok=True)
    (stub / "sleep").write_text("#!/bin/sh\nexit 0\n")
    (stub / "sleep").chmod(0o755)
    # wuji's model list: FAKE_WUJI_MODELS is the response body; unset means wuji is unreachable.
    # The arguments are recorded, so tests can check what was asked for.
    (stub / "curl").write_text('#!/bin/sh\necho "$@" >> "$HOME/../curl-args"\n'
                               '[ -n "$FAKE_WUJI_MODELS" ] || exit 7\nprintf %s "$FAKE_WUJI_MODELS"\n')
    (stub / "curl").chmod(0o755)
    script = Path(__file__).resolve().parent.parent / "agenthost" / "images" / "entrypoint.sh"
    return subprocess.run(["bash", str(script)], env={"HOME": str(home), "AGENTHOST_NAME": "t",
                                                      "PATH": f"{stub}:/usr/bin:/bin", **env},
                          capture_output=True, text=True, check=True).stdout


def test_entrypoint_codex_config(tmp_path):
    """Codex goes through wuji by a custom provider (the built-in openai one prefers websockets)."""
    import tomllib
    home = tmp_path / "home"
    home.mkdir()
    cfg = home / ".codex" / "config.toml"
    run_entrypoint(home, WUJI_URL="http://wuji:8080/", WUJI_TOKEN="wuji_tok")
    text = cfg.read_text()
    assert text.splitlines()[0].startswith("# Managed by AgentHost (wuji)")
    c = tomllib.loads(text)
    assert c["model_provider"] == "wuji" and "model" not in c, "the agent's model comes from Multica"
    p = c["model_providers"]["wuji"]
    assert p["base_url"] == "http://wuji:8080/gateway/openai/v1" and p["wire_api"] == "responses"
    assert p["env_key"] == "WUJI_TOKEN"
    assert p["env_http_headers"] == {"X-Multica-Agent": "AGENTHOST_NAME", "X-Multica-Run-Id": "MULTICA_TASK_ID"}
    assert "wuji_tok" not in text, "the token stays in the environment"
    assert "openai_api_key" not in text.lower() and "OLLAMA" not in text
    run_entrypoint(home, WUJI_URL="http://wuji:8080", WUJI_TOKEN="wuji_tok")  # again: the same file
    assert cfg.read_text() == text
    out = run_entrypoint(home, WUJI_URL='http://x"\n[evil]', WUJI_TOKEN="t")  # not an address: left as it was
    assert "not an http(s) address" in out and cfg.read_text() == text
    run_entrypoint(home)  # no wuji token any more: our file is removed
    assert not cfg.exists()
    cfg.parent.mkdir(exist_ok=True)
    cfg.write_text('model = "mine"\n')  # a config the user wrote is never touched
    assert "not managed by AgentHost" in run_entrypoint(home, WUJI_URL="http://wuji:8080", WUJI_TOKEN="t")
    run_entrypoint(home)
    assert cfg.read_text() == 'model = "mine"\n'


def test_entrypoint_opencode_wuji_config(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    cfg = home / ".config" / "opencode" / "opencode.json"
    listing = {"object": "list", "data": [{"id": "fast"}, {"id": "glm-5.3"}, {"id": "gpt-oss:20b"},
                                          {"id": "bad name"}, {"id": 7}]}
    out = run_entrypoint(home, WUJI_URL="http://wuji:8080/", WUJI_TOKEN="wuji_tok",
                         FAKE_WUJI_MODELS=json.dumps(listing))
    assert "3 models from wuji" in out
    args = (tmp_path / "curl-args").read_text()
    assert "http://wuji:8080/gateway/openai/v1/models" in args and "X-Wuji-Token: wuji_tok" in args
    lines = cfg.read_text().splitlines()
    assert lines[0].startswith("// Managed by AgentHost")
    c = json.loads("\n".join(lines[1:]))
    assert "wuji_tok" not in cfg.read_text()  # the token stays in the environment
    p = c["provider"]["wuji"]
    assert p["options"]["baseURL"] == "{env:WUJI_URL}/gateway/openai/v1" and p["options"]["apiKey"] == "{env:WUJI_TOKEN}"
    assert p["options"]["headers"]["X-Multica-Agent"] == "{env:AGENTHOST_NAME}"
    assert list(p["models"]) == ["fast", "glm-5.3", "gpt-oss:20b"]  # wuji's list, in its order
    assert c["model"] == "wuji/fast" and "small_model" not in c
    # wuji unreachable on a later start: the list from before is kept
    before = cfg.read_text()
    assert "keeping OpenCode's model list" in run_entrypoint(home, WUJI_URL="http://wuji:8080", WUJI_TOKEN="wuji_tok")
    assert cfg.read_text() == before
    run_entrypoint(home)  # no token any more: our file is removed
    assert not cfg.exists()
    # unreachable on first start: nothing written, and the start goes on
    assert "not configured for wuji until the next start" in run_entrypoint(home, WUJI_URL="http://x", WUJI_TOKEN="t")
    assert not cfg.exists()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text("{}")  # a config the user wrote is never touched
    assert "not managed by AgentHost" in run_entrypoint(home, WUJI_TOKEN="wuji_tok", FAKE_WUJI_MODELS="{}")
    assert cfg.read_text() == "{}"