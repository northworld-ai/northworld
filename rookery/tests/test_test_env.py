# SPDX-License-Identifier: AGPL-3.0-only
"""The tests' own environment: it wins over the shell's (a shell that exports the real prefix, token or quotas must
not make the tests act on the real agents' containers and image), and fakes.ah is AgentHost's modules as one."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).parent


def test_the_prefix_is_the_tests_even_when_the_shell_sets_another():
    env = {**os.environ, "AGENTHOST_PREFIX": "agenthost", "AGENTHOST_TOKEN": "x" * 40, "AGENTHOST_MAX_AGENTS": "99",
           "PYTHONPATH": os.pathsep.join([str(TESTS), str(TESTS.parent), os.environ.get("PYTHONPATH", "")])}
    got = subprocess.run([sys.executable, "-c", "import fakes; ah = fakes.ah; "
                          "print(ah.PREFIX, ah.IMAGE, ah.LABEL, ah.TOKEN == 't' * 32, ah.MAX_AGENTS)"],
                         cwd=TESTS, env=env, capture_output=True, text=True, timeout=120)
    assert got.returncode == 0, got.stderr
    assert got.stdout.split() == ["ahtest", "ahtest/agent:latest", "ahtest.managed", "True", "3"]


def test_ah_is_one_namespace_over_agenthosts_modules(monkeypatch):
    """fakes.ah stands for app.py as it was before the split: a name the modules share is one thing, setting it
    through ah sets it in every module that holds it, and undoing sets it back there."""
    import fakes
    from agenthost import board, config
    shared = {}
    for m in fakes.AgentHost.modules():
        if m.__name__ in fakes.OUTSIDE:
            continue
        for k, v in vars(m).items():
            if not k.startswith("__") and not isinstance(v, type(sys)) and k not in fakes.PER_ROLE:
                shared.setdefault(k, set()).add(id(v))
    assert [k for k, ids in shared.items() if len(ids) > 1] == []
    with monkeypatch.context() as mp:
        mp.setattr(fakes.ah, "MULTICA_TOKEN", "elsewhere")
        assert config.MULTICA_TOKEN == board.MULTICA_TOKEN == fakes.ah.MULTICA_TOKEN == "elsewhere"
        assert "elsewhere" in config.own_credentials()  # read where it is, when it is needed
    assert config.MULTICA_TOKEN == board.MULTICA_TOKEN != "elsewhere"
    with pytest.raises(AttributeError, match="each role has its own"):
        fakes.ah.enroll  # noqa: B018 - a role's, never ah's
