#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Tests for providers.py. Run: python3 -I providers/test_providers.py"""
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("providers", HERE / "providers.py")
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)

GOOD = (HERE / "providers.toml").read_text()


def check(text: str) -> list:
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "t.toml"
        f.write_text(text)
        try:
            return P.problems(P.load(f))
        except P.TableError as e:
            return [f"load: {e}"]


def mutate(old: str, new: str) -> str:
    assert old in GOOD, old
    return GOOD.replace(old, new, 1)


class Table(unittest.TestCase):
    def test_shipped_table_is_valid(self):
        self.assertEqual(check(GOOD), [])

    def test_providers_are_the_table(self):
        t = P.load(HERE / "providers.toml")
        self.assertEqual(list(P.providers(t)), ["claude-login", "ollama-key", "codex-key"])
        self.assertEqual(P.providers(t)["claude-login"]["held_by"], "agent")
        self.assertEqual(P.providers(t)["ollama-key"]["held_by"], "gateway")
        self.assertEqual(P.providers(t)["codex-key"]["held_by"], "gateway")
        self.assertEqual(list(P.harnesses(t)), ["claude", "opencode", "codex"])

    def expect(self, text: str, fragment: str):
        got = check(text)
        self.assertTrue(any(fragment in p for p in got), f"{fragment!r} not in {got}")

    def test_held_by_is_gateway_or_agent(self):
        self.expect(mutate('held_by = "gateway"', 'held_by = "everyone"'), "held_by is gateway or agent")
        self.expect(mutate('held_by = "gateway"\n', ""), "held_by is missing")

    def test_secret_rules(self):
        self.expect(mutate('"OLLAMA_API_KEY"', '"CLAUDE_CODE_OAUTH_TOKEN"'), "already claude-login's")
        self.expect(mutate('"OLLAMA_API_KEY"', '"OLLAMA_PASSWORD"'), "must end in _KEY")
        self.expect(mutate('"OLLAMA_API_KEY"', '"ollama_key"'), "environment variable name")
        self.expect(mutate('"OLLAMA_API_KEY"', '"WUJI_API_KEY"'), "uses itself")
        self.expect(mutate('"OLLAMA_API_KEY"', '"NORTHWORLD_PASSWORD_KEY"'), "uses itself")

    def test_references(self):
        self.expect(mutate('harness = "opencode"', 'harness = "gemini"'), "no [harness.gemini]")
        self.expect(mutate('harness = "opencode"', 'harness = "claude"'), "harness.opencode: no provider enables it")

    def test_gateway_secret_needs_a_connection(self):
        self.expect(mutate('wuji_connection = "ollama-cloud"\n', ""), "needs a wuji_connection")
        self.expect(mutate('"ollama-cloud"', '"anthropic-placeholder"'), "already claude-login's")

    def test_expect_pairs_with_note(self):
        self.expect(mutate('expect = "^sk-ant-"\n', ""), "expect_note without expect")
        self.expect(mutate('expect_note = "that', 'unrelated = "that'), "unknown key")
        self.expect(mutate('expect_note = "that', 'unrelated = "that'), "expect needs an expect_note")
        self.expect(mutate('"^sk-ant-"', '"^(sk"'), "isn't a regular expression")

    def test_required_text_and_unknown_keys(self):
        self.expect(mutate('risk = "Stored', 'risk_text = "Stored'), "risk is missing")
        self.expect(mutate('leak = "Whoever has the key can run Ollama Cloud models on your account until you revoke it."', 'leak = ""'), "leak is text, and not empty")
        self.expect(mutate('title = "OpenCode"', 'title = " "'), "title is text, and not empty")
        self.expect(mutate('title = "OpenCode"', "title = 4"), "title is text")

    def test_schema_version(self):
        self.expect(mutate("schema = 1", "schema = 2"), "schema must be 1")
        self.expect(mutate("schema = 1\n", ""), "schema must be 1")

    def test_names_and_models(self):
        self.expect(mutate("[provider.ollama-key]", "[provider.Ollama_Key]"), "load: ")
        self.expect(mutate('model = "wuji/glm-5.3"', 'model = "bad model"'), "isn't a model name")

    def test_shell_subset(self):
        # Things TOML allows but the shell reader cannot be trusted with.
        self.expect(mutate('title = "OpenCode"', "title = 'OpenCode'"), "load: ")
        self.expect(mutate('title = "OpenCode"', 'title = "Open\\"Code"'), "load: ")
        self.expect(mutate('title = "OpenCode"', 'title = """OpenCode"""'), "load: ")
        self.expect(mutate('title = "OpenCode"', 'title = "OpenCode"\ntitle = "Again"'), "load: ")
        self.expect(mutate("[harness.opencode]", "harness.opencode.extra = 1\n[harness.opencode]"), "load: ")
        self.expect(mutate("[provider.ollama-key]", "[provider.claude-login]"), "load: ")

    def test_empty_table(self):
        got = check("schema = 1\n")
        self.assertIn("no [harness.NAME] section", got)
        self.assertIn("no [provider.NAME] section", got)


if __name__ == "__main__":
    unittest.main(argv=["test_providers"], verbosity=1)
