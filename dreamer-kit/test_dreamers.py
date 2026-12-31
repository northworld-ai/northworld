# SPDX-License-Identifier: AGPL-3.0-only
"""Checks that every Dreamer built on the kit keeps the same promises, without running it:
the Rookery's compose subset, a Dockerfile that ships what the script reads, and a README that names every setting.
Run: python3 -m unittest discover -s dreamer-kit"""
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
FOLDERS = sorted(p.parent for p in (ROOT / "dreamers").glob("*/Dockerfile") if "dreamlib.py" in p.read_text())
ALLOWED = {"image", "build", "command", "entrypoint", "working_dir", "environment"}


class EveryDreamer(unittest.TestCase):
    def test_there_are_dreamers(self):
        self.assertGreaterEqual(len(FOLDERS), 9)

    def test_compose_keeps_to_the_rookerys_subset(self):
        for f in FOLDERS:
            text = (f / "compose.yaml").read_text()
            doc = yaml.safe_load(text)
            with self.subTest(f.name):
                self.assertLessEqual(set(doc), {"x-dreamer", "services"})
                self.assertLessEqual(set(doc["x-dreamer"]), {"title", "about", "timeout", "model"})
                self.assertIn(doc["x-dreamer"]["model"], (True, False))
                self.assertNotIn("$", text.replace("$$", ""))
                for name, svc in doc["services"].items():
                    self.assertLessEqual(set(svc), ALLOWED, name)
                    for k, v in svc.get("environment", {}).items():
                        self.assertIsInstance(v, str, k)
                        self.assertFalse(re.search(r"(_KEY|_TOKEN|_SECRET)$|PASSWORD", k) or k.startswith("WUJI_"), k)

    def test_the_dockerfile_ships_every_file_the_script_reads(self):
        for f in FOLDERS:
            copied = " ".join(re.findall(r"^COPY (.*) /app/?$", (f / "Dockerfile").read_text(), re.M)).split()
            with self.subTest(f.name):
                self.assertIn("dreamlib.py", copied)
                self.assertIn("config.yaml", copied)
                scripts = [p for p in f.glob("*.py") if p.name not in ("dreamlib.py",) and not p.name.startswith("test_")]
                self.assertEqual(len(scripts), 1, scripts)
                self.assertIn(scripts[0].name, copied)
                code = scripts[0].read_text()
                for name in set(re.findall(r'["\']([\w.-]+\.(?:yaml|md))["\']', code)):
                    self.assertIn(name, copied, f"{scripts[0].name} reads {name}")
                command = yaml.safe_load((f / "compose.yaml").read_text())["services"]["dreamer"]["command"]
                self.assertEqual(command, ["python", "-I", f"/app/{scripts[0].name}"])
                if yaml.safe_load((f / "compose.yaml").read_text())["x-dreamer"]["model"]:
                    self.assertIn("prompt.md", copied)

    def test_the_readme_names_every_setting(self):
        for f in FOLDERS:
            readme = (f / "README.md").read_text()
            env = yaml.safe_load((f / "compose.yaml").read_text())["services"]["dreamer"]["environment"]
            cfg = yaml.safe_load((f / "config.yaml").read_text())
            with self.subTest(f.name):
                for k in env:
                    if k != "PYTHONDONTWRITEBYTECODE":
                        self.assertTrue(k in readme, f"README does not name {k}")
                for k in cfg:
                    self.assertTrue(k in readme, f"README does not name config.yaml's `{k}`")
                for k in ("label_pattern", "severities", "evidence_kinds"):
                    self.assertIn(k, cfg)

    def test_the_voice_is_first_person_and_has_no_em_dashes(self):
        for f in FOLDERS:
            with self.subTest(f.name):
                readme = (f / "README.md").read_text()
                self.assertRegex(readme, r"\bI('m| )", "the README is in the first person")
                for p in [f / "README.md", f / "config.yaml", *f.glob("*.md"), *f.glob("*.py")]:
                    self.assertNotIn("—", p.read_text(), p.name)
                cfg = yaml.safe_load((f / "config.yaml").read_text())
                claims = cfg.get("claims") or {}
                for k, v in claims.items():
                    if isinstance(v, str) and re.search(r"[A-Za-z]{3}", re.sub(r"\{\w+\}", "", v)):  # not just a filler
                        self.assertRegex(v, r"\b(I|me|my|I'm|I've|I'd)\b", f"claims.{k} is not in the first person")


if __name__ == "__main__":
    unittest.main()
