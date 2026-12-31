# SPDX-License-Identifier: AGPL-3.0-only
"""The tests' own environment wins over the shell's: a shell that exports the real prefix (or token, or quotas)
must not make the tests act on the real agents' containers and image."""
import os
import subprocess
import sys
from pathlib import Path

TESTS = Path(__file__).parent


def test_the_prefix_is_the_tests_even_when_the_shell_sets_another():
    env = {**os.environ, "AGENTHOST_PREFIX": "agenthost", "AGENTHOST_TOKEN": "x" * 40, "AGENTHOST_MAX_AGENTS": "99",
           "PYTHONPATH": os.pathsep.join([str(TESTS), str(TESTS.parent), os.environ.get("PYTHONPATH", "")])}
    got = subprocess.run([sys.executable, "-c", "import fakes; ah = fakes.ah; "
                          "print(ah.PREFIX, ah.IMAGE, ah.LABEL, ah.TOKEN == 't' * 32, ah.MAX_AGENTS)"],
                         cwd=TESTS, env=env, capture_output=True, text=True, timeout=120)
    assert got.returncode == 0, got.stderr
    assert got.stdout.split() == ["ahtest", "ahtest/agent:latest", "ahtest.managed", "True", "3"]
