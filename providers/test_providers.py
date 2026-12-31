#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Tests for table.py (the loader and checks) and providers.py (its command line).
Run: python3 -I providers/test_providers.py"""
import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("table", HERE / "table.py")
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)

GOOD = (HERE / "providers.toml").read_text()
WUJI = (HERE.parent / "wuji" / "wuji.toml").read_text()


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


class Wuji(unittest.TestCase):
    """The table against wuji/wuji.toml: providers.py check fails when either side changes alone."""

    def problems(self, table=GOOD, wuji=WUJI):
        import tomllib
        return P.wuji_problems(tomllib.loads(table), tomllib.loads(wuji))

    def test_shipped_files_agree(self):
        self.assertEqual(self.problems(), [])

    def test_a_connection_renamed_in_wuji_toml_alone(self):
        got = self.problems(wuji=WUJI.replace("[connections.ollama-cloud]", "[connections.ollama]"))
        self.assertEqual(got, ["provider.ollama-key: wuji_connection ollama-cloud is not a connection in "
                               "wuji/wuji.toml (no [connections.ollama-cloud])"])

    def test_the_secret_is_the_key_the_connection_reads(self):
        got = self.problems(wuji=WUJI.replace('api_key_env = "OPENAI_API_KEY"', 'api_key_env = "OPENAI_KEY"'))
        self.assertEqual(len(got), 1)
        self.assertIn("secret OPENAI_API_KEY is neither api_key_env nor catalog_key_env of connection openai", got[0])
        # The Claude login is the placeholder connection's catalog key, not its api_key.
        got = self.problems(wuji=WUJI.replace('catalog_key_env = "CLAUDE_CODE_OAUTH_TOKEN"\n', ""))
        self.assertEqual(len(got), 1)
        self.assertIn("(it has neither)", got[0])

    def test_check_runs_it(self):
        with tempfile.TemporaryDirectory() as d:
            w = Path(d) / "wuji.toml"
            w.write_text(WUJI.replace("[connections.openai]", "[connections.openai-api]"))
            run = lambda *a: subprocess.run([sys.executable, "-I", str(HERE / "providers.py"), "check", *a],
                                            capture_output=True, text=True)
            ok = run()
            self.assertEqual((ok.returncode, ok.stdout), (0, "ok: 3 providers, 3 harnesses\n"), ok.stderr)
            bad = run(str(HERE / "providers.toml"), str(w))
            self.assertEqual(bad.returncode, 1)
            self.assertIn("wuji_connection openai is not a connection in " + str(w), bad.stderr)


class Lenient(unittest.TestCase):
    """What the Rookery reads (read, usable, public) accepts more than the strict checks."""

    def usable(self, text):
        import tomllib
        t = tomllib.loads(text)
        P.usable(t, "t.toml")
        return P.public(t, "t.toml")

    def test_extra_keys_and_an_unused_harness_are_fine(self):
        text = mutate('title = "OpenCode"', 'title = "OpenCode"\nextra = "x"').replace('harness = "codex"', 'harness = "claude"')
        self.assertTrue(check(text))
        self.assertEqual([p["name"] for p in self.usable(text)], ["claude-login", "ollama-key", "codex-key"])

    def test_it_stops_at_the_first_problem(self):
        with self.assertRaisesRegex(P.TableError, r"^t.toml: schema is 2; this AgentHost reads schema 1$"):
            self.usable(mutate("schema = 1", "schema = 2"))


if __name__ == "__main__":
    unittest.main(argv=["test_providers"], verbosity=1)
