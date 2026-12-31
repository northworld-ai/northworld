#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Tests for render.py. Run: python3 -I providers/test_render.py"""
import importlib.util
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("render", HERE / "render.py")
R = importlib.util.module_from_spec(spec)
spec.loader.exec_module(R)


class Render(unittest.TestCase):
    def setUp(self):
        self.t = R.table()
        self.provs = R.P.providers(self.t)

    def test_checked_in_files_match_the_table(self):
        for f, text in R.generated(self.t).items():
            self.assertEqual((R.ROOT / f).read_text(), text, f)

    def test_every_provider_is_in_every_output(self):
        for text in (R.credentials_md(self.t), R.credentials_html(self.t), R.secrets_block(self.t)):
            for p in self.provs.values():
                self.assertIn(p["title"].replace("&", "&amp;"), text)

    def test_agent_held_credentials_are_the_ones_listed_as_unprotected(self):
        bullets = R.against_bullets(self.t)
        for p in self.provs.values():
            self.assertEqual(p["title"] in bullets, p["held_by"] == "agent", p["title"])

    def test_holders_follow_held_by(self):
        md = R.credentials_md(self.t)
        for kind in R.KINDS.values():
            self.assertIn(kind["held"], md)
        # a table with only gateway-held providers never says an agent holds anything
        gw = {"harness": self.t["harness"], "provider": {n: p for n, p in self.provs.items() if p["held_by"] == "gateway"}, "schema": 1}
        self.assertEqual(R.against_bullets(gw), "")
        self.assertNotIn(R.KINDS["agent"]["held"], R.credentials_md(gw))

    def test_the_page_is_not_a_caddy_template_and_names_no_value(self):
        html = R.credentials_html(self.t)
        self.assertNotIn("{{", html)
        self.assertNotIn("sk-", html)

    def test_text_is_escaped_in_html_and_pipes_in_markdown(self):
        t = {"schema": 1, "harness": self.t["harness"], "provider": {"x-key": {**self.provs["ollama-key"], "title": "A <b> & B", "risk": "a | b"}}}
        self.assertIn("A &lt;b&gt; &amp; B", R.credentials_html(t))
        self.assertIn("a \\| b", R.credentials_md(t))

    def test_env_example_lists_each_secret_once_in_the_models_section(self):
        env = (R.ROOT / ".env.example").read_text()
        section = env[env.index(R.ENV_HEAD):].split("\n\n", 1)[0]
        self.assertEqual([l for l in section.splitlines() if not l.startswith("#")],
                         [f"{p['secret']}=" for p in self.provs.values()])
        for p in self.provs.values():
            self.assertEqual(env.count(f"\n{p['secret']}="), 1, p["secret"])
        # one more provider is one more entry, with its hint and where it is held
        t = {**self.t, "provider": {**self.provs, "x-key": {**self.provs["ollama-key"], "secret": "X_API_KEY", "hint": "X: a key."}}}
        self.assertTrue(R.env_models(t).endswith("\n# X: a key. " + R.KINDS["gateway"]["env"] + "\nX_API_KEY=\n"))


if __name__ == "__main__":
    unittest.main(argv=["test_render"], verbosity=1)
