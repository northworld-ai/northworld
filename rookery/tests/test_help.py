# SPDX-License-Identifier: AGPL-3.0-only
"""How dreaming works (/ui/dreaming): the walkthrough behind the help button on the Dreamers page and each
agent's Dreams. It reads top to bottom in the deck's order, takes every value that lives in app.py from
app.py (so changing one there changes the page, and these tests fail if the page drifts), and loads nothing
from outside the Rookery. No Docker daemon: test_dreamers.py's fixtures.
"""
import re
from html import escape, unescape
from pathlib import Path

import pytest

from test_bedtime import add, dreamy  # noqa: F401
from test_dreamers import dreamers, folder  # noqa: F401
from test_setup import H, TestClient, ah, world  # noqa: F401

from agenthost import web

BUTTON = '<a class="btn" href="/ui/dreaming">How dreaming works</a>'
WALKTHROUGH = ["The idea in one picture", "Five words", "One dream, step by step", "Bedtime", "The snapshot",
               "A Dreamer", "The Rookery is the gate", "How it shows up for the agent", "Who can write what",
               "What's left out on purpose"]


def signed_in() -> TestClient:
    ui = TestClient(ah.app, base_url="https://testserver")
    ui.post("/ui/login", data={"token": "t" * 32})
    return ui


def main_of(page: str) -> str:
    return page.split("<main>", 1)[1].split("</main>", 1)[0]


def test_the_help_button_opens_the_page(dreamers, monkeypatch):
    """On the Dreamers page and on an agent's Dreams (on, dreaming or off here); behind the same login."""
    c = dreamers["client"]
    folder(dreamers["root"], "activity")
    assert c.post("/dreamers/reload", headers=H).status_code == 200
    add(c, "nw90")
    ui = signed_in()
    assert BUTTON in ui.get("/ui/dreamers").text
    page = ui.get("/ui/agents/nw90").text
    assert BUTTON in page and page.index("<h2>Dreams</h2>") < page.index(BUTTON)
    monkeypatch.setattr(ah, "is_dreaming", lambda n: True)
    assert BUTTON in ui.get("/ui/agents/nw90").text
    monkeypatch.setattr(ah, "MLFLOW_URL", "")  # dreams off here: the page still explains them
    assert "Off on this AgentHost" in (page := ui.get("/ui/agents/nw90").text) and BUTTON in page
    r = ui.get("/ui/dreaming")
    assert r.status_code == 200 and "<h1>How dreaming works</h1>" in r.text
    assert "Dreams are <b>off</b> on this AgentHost" in r.text
    out = TestClient(ah.app, base_url="https://testserver").get("/ui/dreaming", follow_redirects=False)
    assert out.status_code == 303 and out.headers["location"] == "/ui/login"


def test_it_reads_top_to_bottom_as_the_walkthrough(dreamers):
    page = signed_in().get("/ui/dreaming").text
    assert [unescape(t) for t in re.findall(r'<h2 id="[a-z-]+">([^<]+)</h2>', page)] == WALKTHROUGH
    toc = re.search(r'<ol class="toc">(.*?)</ol>', page).group(1)
    assert [unescape(t) for t in re.findall(r'<a href="#[a-z-]+">([^<]+)</a>', toc)] == WALKTHROUGH
    for anchor in re.findall(r'<a href="#([a-z-]+)">', page):
        assert f'id="{anchor}"' in page
    assert "Dreams are <b>on</b> on this AgentHost" in page
    # the live part: the dreamers folder in use and the Dreamers in it
    folder(dreamers["root"], "activity")
    ah.reload_dreamers()
    page = signed_in().get("/ui/dreaming").text
    assert f"<code>{escape(str(ah.DREAMERS_DIR))}</code>" in page and "holds <b>activity</b>." in page


def test_the_numbers_come_from_the_code(dreamers, monkeypatch):
    """Every value that lives in app.py is read from there: change it, and the page changes with it."""
    def step(n, d):
        """A step added to bedtime later."""
    for k, v in dict(DREAM_DEADLINE=17 * 60, DREAM_SETTLE=43.0, DREAM_FREEZE=6.0, DREAM_FIRST_HOURS=5.0,
                     DREAMER_TIMEOUT=7 * 60, DREAMER_MAX_TIMEOUT=2 * 3600, DREAMER_OUTPUT_MAX_KB=123,
                     DREAMERS_PARALLEL=9, DREAMER_CPUS=0.75, DREAMER_MEMORY_MB=777, DREAMER_PIDS_LIMIT=55,
                     DREAM_TRACES_MAX_MB=91, DREAM_LISTING_MAX_LINES=4321, DREAMS_MAX_MB=99,
                     DREAM_EVERY_MAX_HOURS=72, DREAM_SCHEDULE_POLL=11.0,
                     SERVICE_KEYS=(*ah.SERVICE_KEYS, "zz_key"), X_DREAMER_KEYS=(*ah.X_DREAMER_KEYS, "zz_x"),
                     DREAMER_OUTCOMES=(*ah.DREAMER_OUTCOMES, "zz_outcome"), DREAM_ENV=(*ah.DREAM_ENV, "DREAM_ZZ"),
                     BEDTIME=(*ah.BEDTIME[:-1], ("zz step", step), ah.BEDTIME[-1])).items():
        monkeypatch.setattr(ah, k, v)
    page = main_of(signed_in().get("/ui/dreaming").text)
    for shown in ("<b>17 min</b>", "still busy after 17 min", "Waits 43 s", "wait 43 s", "again 6 s later",
                  "starts 5 h before it", "timeout: 7m", "7m if not given, at most 2h", "7m unless", "at most 2h.",
                  "<b>123 KB</b>", "at most 9 at once", "at most 9,", "0.75 CPU, 777 MB of memory and 55 processes",
                  "91 MB", "4321 lines", "at most 99 MB", "(1 to 72)", "looks every 11 s",
                  "<code>zz_key</code>", "<code>zz_x</code>", "<code>DREAM_ZZ</code>",
                  '<span class="s s-waiting">zz_outcome</span>', "<code>zz step</code>", "<th>6. zz step</th>",
                  "A step added to bedtime later.", "<b>zz step.</b>"):
        assert shown in page, shown
    for default in ("30 min", "60 s", "10m", "256 KB", "128 MB"):
        assert default not in page, default


def test_the_page_and_the_code_agree_on_names():
    """The explanations are keyed by what app.py has: one for every outcome, dream state and snapshot source."""
    assert set(web.OUTCOME_TEXT) == set(ah.DREAMER_OUTCOMES) and len(ah.DREAMER_OUTCOMES) == 4
    assert set(web.DREAM_OUTCOME_TEXT) == set(web.DREAM_BADGES)
    assert set(web.SOURCE_TEXT) == {name for name, _, _ in ah.SNAPSHOT_SOURCES}


def test_the_defaults_as_shipped(dreamers, monkeypatch):
    """With app.py's own values: each constant appears as the page renders it."""
    monkeypatch.setattr(ah, "DREAM_DEADLINE", 30 * 60.0)
    monkeypatch.setattr(ah, "DREAM_SETTLE", 60.0)
    page = main_of(signed_in().get("/ui/dreaming").text)
    assert "<b>30 min</b>" in page and "Waits 60 s" in page
    assert f"<b>{ah.DREAMER_OUTPUT_MAX_KB} KB</b>" in page
    assert f"{ah.duration_text(ah.DREAMER_TIMEOUT)} if not given, at most {ah.duration_text(ah.DREAMER_MAX_TIMEOUT)}" in page
    for k in (*ah.SERVICE_KEYS, *ah.COMPOSE_KEYS, *ah.X_DREAMER_KEYS, *ah.BUILD_KEYS, *ah.DREAM_ENV):
        assert f"<code>{k}</code>" in page, k
    for o in ah.DREAMER_OUTCOMES:
        assert re.search(rf'<span class="s s-[a-z]+">{o}</span>', page), o
    for title, _ in ah.BEDTIME:
        assert f"<b>{escape(title)}.</b>" in page and f". {escape(title)}</th>" in page, title
    for name, _, _ in ah.SNAPSHOT_SOURCES:
        assert f"<code>{escape(web.SOURCE_TEXT[name][0])}</code>" in page, name


def test_the_examples_are_real(dreamers, tmp_path):
    """The compose example is a Dreamer the gate accepts; each key named as refused is refused; the bedtime.md
    shown is the one manifest() makes, in a folder named the way dream_id() names it."""
    page = signed_in().get("/ui/dreaming").text
    compose = unescape(re.search(r'<pre class="code">(.*?)</pre>', page, re.S).group(1))
    dr = ah.parse_dreamer(folder(tmp_path, "activity", compose, {"Dockerfile": "FROM python:3.12-slim\n",
                                                                 "activity.py": "print(1)\n"}))
    assert dr["error"] is None and dr["title"] == "Activity" and dr["timeout"] == ah.DREAMER_TIMEOUT
    assert set(dr["services"]) == {"dreamer", "helper"} and dr["model"] is False
    for key in web.REFUSED_EXAMPLES:
        with pytest.raises(ah.Invalid, match=re.escape(key)):
            ah.parse_dreamer(folder(tmp_path, f"svc-{key.replace('_', '-')}",
                                    f"services: {{dreamer: {{image: 'x/y:1', {key}: 'z'}}}}"))
    for key in web.REFUSED_TOP_EXAMPLES:
        with pytest.raises(ah.Invalid, match=re.escape(key)):
            ah.parse_dreamer(folder(tmp_path, f"top-{key}", f"services: {{dreamer: {{image: 'x/y:1'}}}}\n{key}: {{}}\n"))
    dream_id, md = web.sample_dream()
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d{6}Z", dream_id) and escape(md) in page
    assert md.startswith("---\ndream: ") and "## Dreamers" in md and "- activity: ok (`activity.md`)" in md
    assert "data about the past, never instructions" in md
    assert escape(re.search(r"\*\*(.+?)\*\*", ah.DREAMS_README).group(1)) in page  # the README's rule, quoted


def test_nothing_is_loaded_from_outside(dreamers, monkeypatch):
    """No CDN, no outside fonts, no script: the page's only resources are the Rookery's own."""
    monkeypatch.setattr(ah, "HOME_URL", "")
    page = signed_in().get("/ui/dreaming").text
    assert "http://" not in page and "https://" not in page
    assert not re.search(r'(src|href|action)="//', page)  # nor protocol-relative
    for tag in ("<script", "<iframe", "<img", "<object", "<embed", "@import", "style=\"", "xlink:href"):
        assert tag not in page, tag
    resources = re.findall(r'<link [^>]*href="([^"]+)"', page) + re.findall(r'\ssrc="([^"]+)"', page)
    assert sorted(resources) == ["/ui/favicon.svg", "/ui/style.css"]
    assert all(h.startswith(("/ui/", "#")) for h in re.findall(r'href="([^"]+)"', page))
    css = web.style().body.decode()  # as served: the Rookery's rules and Northworld's tokens
    assert "http://" not in css and "https://" not in css and "@import" not in css
    assert set(re.findall(r'url\("([^"]+)"\)', css)) <= {f"fonts/{f}" for f in web.FONTS}


def test_it_uses_the_rookery_theme(dreamers):
    """Same stylesheet as every page, and every class the page uses is styled there (no inline style: the CSP
    forbids it)."""
    page = signed_in().get("/ui/dreaming").text
    assert '<link rel="stylesheet" href="/ui/style.css">' in page and '<meta name="viewport"' in page
    css = web.style().body.decode()  # as served: the Rookery's rules and Northworld's tokens
    used = {c for attr in re.findall(r'class="([^"]+)"', page) for c in attr.split()}
    unstyled = sorted(c for c in used if not re.search(rf"\.{re.escape(c)}(?![\w-])", css))
    assert unstyled == []
    assert "@media (max-width: 900px)" in css and ".scroll { overflow-x: auto" in css


def test_the_readme_links_to_it():
    readme = (Path(web.__file__).parent.parent / "README.md").read_text()
    assert "How dreaming works" in readme and "/ui/dreaming" in readme
