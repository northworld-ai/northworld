# SPDX-License-Identifier: AGPL-3.0-only
"""The snapshot's other sources, next to MLflow: the Multica issues the agent took part in, the Forgejo PRs it
opened, and a listing of its home folder. Each is read with the agent's own credentials, each is optional (one
that fails is named in bedtime.md and the dream carries on), and none of them holds a credential.

No Docker daemon: Forgejo and Multica are test_setup.py's fakes (which refuse to answer these reads with any
token but the agent's own), MLflow is test_bedtime.py's, and the home volume is a directory that AgentHost's own
listing script walks. tests/test_forgejo_ssh.py checks the Forgejo source against a real Forgejo.
"""
import io
import json
import os
import sys
import subprocess
import tarfile
from datetime import timedelta
from unittest import mock

import pytest

from test_bedtime import T0, add, dream_now, dreamy, recorded  # noqa: F401
from test_setup import H, ah, world  # noqa: F401

N = "nw70"


def at(delta: timedelta) -> str:
    return ah.utc(T0 + delta)


def issue(identifier, active, assignee=None, **more):
    return {"id": f"id-{identifier.lower()}", "identifier": identifier, "title": f"Title of {identifier}",
            "status": "in_progress", "priority": "none", "assignee_type": "agent" if assignee else None,
            "assignee_id": assignee, "creator_type": "member", "creator_id": "u-kpom", "parent_issue_id": None,
            "created_at": at(-timedelta(days=3)), "updated_at": active, "last_activity_at": active,
            "description": f"What {identifier} asks", **more}


def comment(i, author, when, content, kind="agent"):
    return {"id": f"c-{i}", "issue_id": "x", "author_type": kind, "author_id": author, "content": content,
            "type": "comment", "parent_id": None, "created_at": when, "updated_at": when}


@pytest.fixture
def worked(dreamy):
    """Agent nw70 has worked a ticket (PRAX-70, assigned to it), commented on another, called the model
    about a third, opened a PR, and has a checkout in its home. Credentials are sprinkled where an agent's
    work can leave them: a comment, a review, a file name."""
    c, mu, fj, ml = dreamy["client"], dreamy["multica"], dreamy["forgejo"], dreamy["mlflow"]
    add(c, N)
    a = ah.state[N]
    wuji, forgejo_token = a["wuji"]["token"], a["forgejo"]["token"]
    mu.agents += [{"id": "ag-nw70", "name": "Nw70", "permission_mode": "public_to"},
                  {"id": "ag-bob", "name": "Bob", "permission_mode": "public_to"}]
    h = timedelta(hours=1)
    mu.issues = [
        issue("PRAX-70", at(-h), "ag-nw70"),  # assigned to it
        issue("PRAX-71", at(-2 * h), "ag-bob"),  # it commented on it
        issue("PRAX-72", at(-3 * h)),  # it commented, but before the window
        issue("PRAX-73", at(-3 * h)),  # active, nothing of its
        issue("PRAX-74", at(-40 * h)),  # inactive in the window, but its calls name it
        issue("PRAX-75", at(-h)),  # its calls name it, and it can't see it
        issue("PRAX-76", at(-30 * h), "ag-nw70"),  # assigned, but not active in the window
    ]
    mu.hidden = {"id-prax-75"}
    mu.comments = {
        "id-prax-70": [comment(1, "u-kpom", at(-5 * h), "Please do the thing", kind="member"),
                       comment(2, "ag-nw70", at(-2 * h), f"Done; pushed with {forgejo_token}"),
                       comment(3, "ag-bob", at(-h), "Looks good")],
        "id-prax-71": [comment(4, "ag-nw70", at(-2 * h), "A note from nw70")],
        "id-prax-72": [comment(5, "ag-nw70", at(-30 * h), "Old news"), comment(6, "u-kpom", at(-3 * h), "Hm",
                                                                              kind="member")],
        "id-prax-73": [comment(7, "ag-bob", at(-3 * h), "Bob's own")],
    }
    ml.add(N, T0 - 2 * h, issue="PRAX-70")
    ml.add(N, T0 - 1 * h, issue="PRAX-74")
    ml.add(N, T0 - 1 * h, issue="PRAX-75")
    user = a["forgejo"]["user"]
    fj.pulls = [
        {"repo": f"{user}/AgentHostRookery", "number": 3, "title": "Snapshot sources", "author": user,
         "updated": at(-h), "body": "Adds the sources. Closes PRAX-70.",
         "commits": ["Add the multica source", "Add the home listing"],
         "reviews": [{"id": 11, "user": "kpom", "state": "REQUEST_CHANGES", "body": "Two things",
                      "comments": ["Rename this", f"Why is {wuji} here?"]}],
         "comments": [("kpom", "Thanks!")]},
        {"repo": f"{user}/old", "number": 1, "title": "Old", "author": user, "updated": at(-30 * h), "body": "",
         "commits": [], "reviews": [], "comments": []},
        {"repo": "kpom/other", "number": 9, "title": "Not its", "author": "kpom", "updated": at(-h), "body": "",
         "commits": [], "reviews": [], "comments": []},
    ]
    home = dreamy["world_tmp"] / "homes" / N
    (home / "src" / "AgentHostRookery" / ".git" / "objects").mkdir(parents=True)
    (home / "src" / "AgentHostRookery" / ".git" / "HEAD").write_text("ref: refs/heads/dream\n")
    (home / "src" / "AgentHostRookery" / "app.py").write_text("SECRET-CONTENT = 'never in the listing'\n")
    (home / "node_modules" / "left-pad").mkdir(parents=True)
    (home / "node_modules" / "left-pad" / "index.js").write_text("x")
    (home / ".cache" / "pip").mkdir(parents=True)
    (home / "go" / "pkg" / "mod" / "golang.org").mkdir(parents=True)
    (home / "go" / "src").mkdir(parents=True)
    (home / "odd\nname").write_text("")
    (home / f"notes-{wuji}.txt").write_text("")
    return {**dreamy, "home": home}


def snapshot(d, n=N) -> dict:
    (snap,) = d["seen"][n]
    return snap


def test_a_dream_holds_the_issue_the_pr_and_the_listing(worked):
    """After the agent worked a ticket and opened a PR: the snapshot has that issue with its comments, that PR
    with its reviews, and a listing with the checkout's path and no file contents."""
    c, mu, fj = worked["client"], worked["multica"], worked["forgejo"]
    last = dream_now(c, N)
    assert last["state"] == "ok", last
    snap = snapshot(worked)
    assert {p for p in snap if not p.startswith(("mlflow/", "bedtime"))} == {
        "multica/index.json", "multica/PRAX-70.json", "multica/PRAX-71.json", "multica/PRAX-74.json",
        "forgejo/index.json", "forgejo/ahtest-nw70/AgentHostRookery/3.json", "home/listing.txt"}
    # Multica: why each issue is in, and the issue with all its comments.
    index = json.loads(snap["multica/index.json"])
    assert index["multica_agent"] == "ag-nw70" and index["looked_through_all"] is True
    assert {x["issue"]: x["why"] for x in index["issues"] if "error" in x} == {"PRAX-75": ["in its calls"]}
    assert {x["issue"]: x["why"] for x in index["issues"] if "error" not in x} == {
        "PRAX-70": ["assigned", "commented", "in its calls"], "PRAX-71": ["commented"], "PRAX-74": ["in its calls"]}
    prax70 = json.loads(snap["multica/PRAX-70.json"])
    assert prax70["title"] == "Title of PRAX-70" and prax70["description"] == "What PRAX-70 asks"
    assert [(x["author"]["name"], x["by_this_agent"], x["content"]) for x in prax70["comments"]] == [
        (None, False, "Please do the thing"), ("Nw70", True, "Done; pushed with [REDACTED]"),
        ("Bob", False, "Looks good")]
    assert prax70["assignee"] == {"type": "agent", "id": "ag-nw70", "name": "Nw70"}
    assert prax70["comments_truncated"] is False
    assert prax70["why"] == ["assigned", "commented", "in its calls"]  # found by its id, and named by a tag
    # Forgejo: its PR in the window, with commits, reviews and their comments; not its older one, nor another's.
    pr = json.loads(snap["forgejo/ahtest-nw70/AgentHostRookery/3.json"])
    assert pr["title"] == "Snapshot sources" and pr["author"] == "ahtest-nw70" and pr["head"]["ref"] == "dream-5"
    assert [x["message"] for x in pr["commits"]] == ["Add the multica source", "Add the home listing"]
    (review,) = pr["reviews"]
    assert review["reviewer"] == "kpom" and review["state"] == "REQUEST_CHANGES"
    assert [x["body"] for x in review["comments"]] == ["Rename this", "Why is [REDACTED] here?"]
    assert pr["comments"] == [{"author": "kpom", "created_at": at(-timedelta(hours=1)), "body": "Thanks!"}]
    assert "http" not in snap["forgejo/ahtest-nw70/AgentHostRookery/3.json"].decode()  # no URL, no live handle
    assert [x["pull"] for x in json.loads(snap["forgejo/index.json"])["pulls"]] == ["ahtest-nw70/AgentHostRookery#3"]
    # The listing: names, sizes and times, the checkout's path, never what a file holds.
    listing = snap["home/listing.txt"].decode()
    lines = {x.split("\t", 2)[2] for x in listing.splitlines() if not x.startswith("#")}
    assert {"src/", "src/AgentHostRookery/", "src/AgentHostRookery/app.py", ".ssh/id_ed25519", "go/src/",
            "src/AgentHostRookery/.git/\t(not listed: caches and dependencies)",
            "node_modules/\t(not listed: caches and dependencies)", ".cache/\t(not listed: caches and dependencies)",
            "go/pkg/mod/\t(not listed: caches and dependencies)", "odd\\x0aname", "notes-[REDACTED].txt"} <= lines
    assert "SECRET-CONTENT" not in listing and "left-pad" not in listing and "golang.org" not in listing
    assert "HEAD" not in listing and "never in the listing" not in listing
    # bedtime.md says what each source returned.
    md = recorded(fj, N)["2026-12-31T041200Z/bedtime.md"]
    assert "\nissues: 3\npulls: 1\nlisting_lines: " in md and "\nsources_failed: []\n" in md
    assert ("| multica | `multica/index.json` | 3 issues it took part in (1 assigned, 2 commented on, the rest "
            "named by its calls), 4 comments,") in md
    assert "; 1 could not be read (see the index); 1 credential replaced by [REDACTED] |" in md
    assert "| forgejo | `forgejo/index.json` | 1 PR, 2 commits, 1 review," in md
    assert "| home | `home/listing.txt` | " in md
    # Read as the agent, with read calls only (the fakes refuse anything else).
    assert {h["Authorization"] for m, p, h, _ in mu.calls if p.startswith("/api/issues")} == {
        f"Bearer {ah.state[N]['multica']['token']}"}
    pulls = [(m, h["Authorization"]) for m, p, h, _ in fj.calls if p.startswith("/api/v1/repos/") and "/dreams/" not in p]
    assert pulls and set(pulls) == {("GET", f"token {ah.state[N]['forgejo']['token']}")}


def test_no_credential_anywhere_in_the_snapshot(worked):
    """The same exact-match scan as the Dreamers' output check (credential_in), over every file in the
    snapshot: nothing. The credentials were there to find: in a comment, a review and a file name."""
    assert dream_now(worked["client"], N)["state"] == "ok"
    snap = snapshot(worked)
    assert sum(v.count(b"[REDACTED]") for v in snap.values()) >= 4
    for path, data in snap.items():
        assert ah.credential_in(N, data.decode("utf-8", errors="replace")) is None, path
        for value in ah.credentials(ah.state[N]):
            assert value.encode() not in data, path


def test_a_source_that_would_leak_a_credential_is_left_out(worked, monkeypatch):
    """Should a source write a credential (here: with its replacing turned off), the scan finds it, and that
    source is left out of the snapshot and named as failed: the guarantee doesn't rest on each source."""
    monkeypatch.setattr(ah, "scrub", lambda text, secrets: (text, 0))
    last = dream_now(worked["client"], N)
    assert last["state"] == "ok", last
    snap = snapshot(worked)
    assert not any(p.startswith(("multica/", "forgejo/", "home/")) for p in snap)
    md = recorded(worked["forgejo"], N)["2026-12-31T041200Z/bedtime.md"]
    assert "| multica | `–` | failed: multica/PRAX-70.json holds a credential AgentHost holds for this agent, so it " \
           "was left out |" in md
    assert "forgejo/ahtest-nw70/AgentHostRookery/3.json holds a credential" in md
    assert "home/listing.txt holds a credential" in md and "sources_failed: [multica, forgejo, home]" in md
    for path, data in snap.items():
        assert ah.credential_in(N, data.decode()) is None, path


def test_unreachable_sources_are_named_and_the_dream_completes(worked, monkeypatch):
    """Multica down (the agent was stopped, so bedtime needs Multica for nothing else) and Forgejo refusing its
    PR reads: the dream completes, with MLflow and the listing, and bedtime.md names both failed sources."""
    c = worked["client"]
    assert c.post(f"/agents/{N}/stop", headers=H).status_code == 200
    monkeypatch.setattr(ah, "MULTICA_API_URL", "http://127.0.0.1:9")
    worked["forgejo"].fail_pulls = 503
    last = dream_now(c, N)
    assert last["state"] == "ok", last
    assert "multica: failed: multica: cannot reach http://127.0.0.1:9" in last["detail"]
    md = recorded(worked["forgejo"], N)["2026-12-31T041200Z/bedtime.md"]
    assert "sources_failed: [multica, forgejo]" in md
    assert "| multica | `–` | failed: multica: cannot reach http://127.0.0.1:9" in md
    assert "| forgejo | `–` | failed: forgejo: 503" in md and "| home | `home/listing.txt` | " in md
    assert set(snapshot(worked)) == {"bedtime.md", "mlflow/traces.jsonl", "home/listing.txt"}
    assert ah.state[N]["dream"]["to"] == "2026-12-31T04:12:00Z"  # it counts: the window moved


def test_sources_that_are_not_set_up_are_off(worked, monkeypatch):
    monkeypatch.setattr(ah, "MULTICA_WORKSPACE", "")
    assert dream_now(worked["client"], N)["state"] == "ok"
    md = recorded(worked["forgejo"], N)["2026-12-31T041200Z/bedtime.md"]
    assert "| multica | `–` | off: Multica is not configured (MULTICA_WORKSPACE) |" in md
    assert "sources_failed: []" in md


def test_each_source_has_a_cap(worked, monkeypatch):
    """Past its cap a source keeps what came first, its index still lists everything, and bedtime.md says so."""
    monkeypatch.setattr(ah, "DREAM_MULTICA_MAX_MB", 1500 / 2**20)  # room for one issue file
    monkeypatch.setattr(ah, "DREAM_FORGEJO_MAX_MB", 10 / 2**20)  # room for none
    monkeypatch.setattr(ah, "DREAM_LISTING_MAX_LINES", 5)
    assert dream_now(worked["client"], N)["state"] == "ok"
    snap = snapshot(worked)
    index = json.loads(snap["multica/index.json"])["issues"]
    assert [x["issue"] for x in index if x.get("file")] == ["PRAX-70"]
    assert {x["issue"] for x in index if "file" in x and not x["file"]} == {"PRAX-71", "PRAX-74"}
    assert [p for p in snap if p.startswith("forgejo/")] == ["forgejo/index.json"]
    listing = snap["home/listing.txt"].decode().splitlines()
    assert len([x for x in listing if not x.startswith("#")]) == 5 and listing[-1].startswith("# cut here")
    md = recorded(worked["forgejo"], N)["2026-12-31T041200Z/bedtime.md"]
    assert "truncated: 1 of the 3 issues kept (AGENTHOST_DREAM_MULTICA_MAX_MB is" in md
    assert "truncated: 0 of the 1 PRs kept" in md and "listing_lines: 5" in md
    assert "truncated at 5 lines or 4 MB (AGENTHOST_DREAM_LISTING_MAX_LINES)" in md


def test_multica_looks_through_a_bounded_number_of_issues(worked, monkeypatch):
    mu = worked["multica"]
    mu.issues = [issue(f"PRAX-{100 + i}", at(-timedelta(minutes=i + 1))) for i in range(250)] + mu.issues
    monkeypatch.setattr(ah, "DREAM_MULTICA_SCAN", 120)
    assert dream_now(worked["client"], N)["state"] == "ok"
    index = json.loads(snapshot(worked)["multica/index.json"])
    assert index["looked_through"] == 120 and index["looked_through_all"] is False
    md = recorded(worked["forgejo"], N)["2026-12-31T041200Z/bedtime.md"]
    assert "only the 120 issues most recently active were looked through" in md
    # The newest 120 were all others' issues, so PRAX-70 is in by its calls alone.
    assert {x["issue"] for x in index["issues"] if "error" not in x} == {"PRAX-70", "PRAX-74"}


def test_multica_takes_a_bounded_number_of_issues(worked, monkeypatch):
    """The issues its calls name come first, and at most DREAM_MULTICA_ISSUES are taken (the tag is the
    container's own word, so it can't make the snapshot read without end)."""
    monkeypatch.setattr(ah, "DREAM_MULTICA_ISSUES", 1)
    assert dream_now(worked["client"], N)["state"] == "ok"
    index = json.loads(snapshot(worked)["multica/index.json"])
    assert [x["issue"] for x in index["issues"]] == ["PRAX-70"] and index["more_than"] == 1
    assert "only the first 1 issues were taken" in recorded(worked["forgejo"], N)["2026-12-31T041200Z/bedtime.md"]


def test_no_multica_agent_still_takes_the_issues_its_calls_name(worked):
    worked["multica"].agents[:] = [x for x in worked["multica"].agents if x["id"] != "ag-nw70"]
    assert dream_now(worked["client"], N)["state"] == "ok"
    index = json.loads(snapshot(worked)["multica/index.json"])
    assert index["multica_agent"] is None
    assert {x["issue"]: x["why"] for x in index["issues"] if "error" not in x} == {
        "PRAX-70": ["in its calls"], "PRAX-74": ["in its calls"]}
    md = recorded(worked["forgejo"], N)["2026-12-31T041200Z/bedtime.md"]
    assert "there is no Multica agent Nw70, so only the issues its calls name are in" in md


def test_the_listing_is_made_only_while_the_agent_is_stopped(worked, monkeypatch):
    """bedtime stops the agent before the snapshot. Were it running anyway, its home isn't listed."""
    monkeypatch.setattr(ah, "container", lambda n: mock.Mock(status="running"))
    with pytest.raises(ValueError, match="the agent is running: its home is listed only while it is stopped"):
        ah.snapshot_home(N, {}, worked["world_tmp"] / "snap")


def test_listing_script_escapes_names_and_marks_what_it_cannot_read(tmp_path):
    home = tmp_path / "home"
    (home / "locked").mkdir(parents=True)
    (home / "locked" / "inside").write_text("x")
    (home / "tab\there").write_text("12345")
    os.symlink("/etc/passwd", home / "link")
    (home / os.fsdecode(b"bad\xffbyte")).write_text("")
    (home / "back\\slash").write_text("")
    (home / "locked").chmod(0)
    try:
        out = subprocess.run([sys.executable, "-I", "-c", ah.LISTING_SCRIPT], check=True, capture_output=True,
                             env={**ah.listing_env(str(home)), "PATH": "/usr/bin:/bin"}).stdout.decode()
    finally:
        (home / "locked").chmod(0o755)
    rows = [x.split("\t") for x in out.splitlines()]
    assert all(len(r) in (3, 4) for r in rows)
    by_path = {r[2]: r for r in rows}
    assert by_path["tab\\x09here"][1] == "5" and by_path["link@"][1] == "-"
    assert "bad\\xffbyte" in by_path and "back\\x5cslash" in by_path and "locked/" in by_path
    if os.geteuid() != 0:  # root reads it anyway
        assert ["-", "-", "locked/", "(could not be read)"] in rows and "locked/inside" not in by_path
    assert "passwd" not in out.replace("link@", "")


def test_listing_container_gets_the_home_read_only_and_nothing_else(monkeypatch):
    """The one-shot listing container: the agent image as uid 1000, no capabilities, no network, a read-only
    root, and only the agent's home volume, read-only. It is given no credential."""
    dk = mock.MagicMock()
    dk.containers.run.return_value = b"2026-12-31T04:00:00Z\t-\tsrc/\n"
    monkeypatch.setattr(ah, "dk", dk)
    monkeypatch.setattr(ah, "build", lambda: mock.Mock(id="img-1"))
    assert ah.home_listing_raw("nwl") == b"2026-12-31T04:00:00Z\t-\tsrc/\n"
    dk.volumes.get.assert_called_once_with("ahtest-nwl-home")
    (img,), kw = dk.containers.run.call_args
    assert img == "img-1" and kw["entrypoint"][:3] == ["python3", "-I", "-c"]
    assert kw["volumes"] == {"ahtest-nwl-home": {"bind": "/home/node", "mode": "ro"}}
    assert kw["network_disabled"] is True and kw["cap_drop"] == ["ALL"] and kw["user"] == "1000:1000"
    assert kw["read_only"] is True and kw["remove"] is True and kw["stderr"] is False
    assert set(kw["environment"]) == {"LISTING"}
    cfg = json.loads(kw["environment"]["LISTING"])
    assert cfg["root"] == "/home/node" and "node_modules" in cfg["names"] and "go/pkg/mod" in cfg["paths"]
    dk.volumes.get.side_effect = ah.NotFound("gone")
    with pytest.raises(ValueError, match="the agent has no home volume"):
        ah.home_listing_raw("nwl")


def test_the_whole_snapshot_goes_to_the_volume(worked, monkeypatch):
    """The snapshot volume gets every source's files (here as the tar AgentHost puts in its one-shot container)."""
    put = []
    monkeypatch.setattr(ah, "snapshot_write", lambda n, root: put.append(sorted(
        p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())))
    assert dream_now(worked["client"], N)["state"] == "ok"
    (names,) = put
    assert "multica/PRAX-70.json" in names and "forgejo/index.json" in names and "home/listing.txt" in names
    buf = io.BytesIO()
    root = worked["world_tmp"] / "t"
    (root / "multica").mkdir(parents=True)
    (root / "multica" / "index.json").write_text("{}")
    ah.snapshot_tar(root, buf)
    assert tarfile.open(fileobj=io.BytesIO(buf.getvalue())).getnames() == ["multica", "multica/index.json"]
