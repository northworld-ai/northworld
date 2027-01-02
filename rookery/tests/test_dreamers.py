# SPDX-License-Identifier: AGPL-3.0-only
"""Dreamers: folders with a compose file, read at run time; turned on per agent; run in parallel on a dream's
snapshot, each from AgentHost's own container template; their one output file checked before it is committed.

No Docker daemon. The registry tests use stub folders only. The runner tests use conftest.py's `dreamers`: fakes.py's
FakeDreamerDocker, which records every option AgentHost passes to Docker and plays each Dreamer's part (what it
exits with and what it leaves in /out), on top of the `dreamy` world (Forgejo, Multica, MLflow, the snapshot
volume as a folder).
"""
import json
import shutil
from datetime import timedelta

import pytest

from fakes import (COMPOSE, T0, H, TestClient, add, ah, dream_now, folder, on_disk, parse, recorded, refused,
                   turn_on)


# --- The registry: what a compose file may say -------------------------------------------
def test_the_example_dreamer_parses(tmp_path):
    dr = parse(tmp_path, """\
        x-dreamer:
          title: Activity
          about: Counts what happened in the window
          timeout: 10m
          model: false
        services:
          dreamer:
            build: .
            command: ["python", "/app/activity.py"]
            environment: {LEVEL: brief, N: 3, ENABLED: true, COST: "$$5"}
          helper:
            image: example/classifier:1.2
            entrypoint: serve --port 80
            working_dir: /srv
        """)
    assert dr["title"] == "Activity" and dr["timeout"] == 600 and dr["model"] is False and dr["error"] is None
    d, h = dr["services"]["dreamer"], dr["services"]["helper"]
    assert d["command"] == ["python", "/app/activity.py"] and d["image"] is None
    assert d["environment"] == {"LEVEL": "brief", "N": "3", "ENABLED": "true", "COST": "$5"}  # $$ is a literal $
    assert d["build"]["context"] == str((tmp_path / "x").resolve()) and d["build"]["dockerfile"] == "Dockerfile"
    assert d["build"]["tag"].startswith("ahtest/dreamer-x:") and len(d["build"]["tag"].rpartition(":")[2]) == 16
    assert h == {"image": "example/classifier:1.2", "build": None, "command": None,
                 "entrypoint": ["serve", "--port", "80"], "working_dir": "/srv", "environment": {}}


@pytest.mark.parametrize("key", ["volumes", "privileged", "cap_add", "network_mode", "ports", "devices", "user", "pid",
                                 "security_opt", "deploy", "networks", "restart", "labels", "env_file", "tmpfs",
                                 "ipc", "extra_hosts", "depends_on", "secrets", "read_only", "init"])
def test_every_other_service_key_is_refused_by_name(tmp_path, key):
    why = refused(tmp_path, f"""\
        services:
          dreamer:
            image: python:3.12-slim
            {key}: x
        """)
    assert why.startswith(f"services.dreamer.{key}: not allowed") and "image, build, command" in why


@pytest.mark.parametrize("key", ["networks", "volumes", "secrets", "configs", "name", "version", "x-other"])
def test_top_level_keys_other_than_services_are_refused(tmp_path, key):
    why = refused(tmp_path, f"""\
        services:
          dreamer: {{image: python:3.12-slim}}
        {key}: {{}}
        """)
    assert why.startswith(f"{key}: not allowed")


def test_a_helper_service_is_held_to_the_same_rules(tmp_path):
    why = refused(tmp_path, """\
        services:
          dreamer: {image: python:3.12-slim}
          helper: {image: x/y:1, volumes: ["/:/host"], privileged: true}
        """)
    assert why.startswith("services.helper.volumes, services.helper.privileged: not allowed")


@pytest.mark.parametrize("where, value", [("environment: {A: '${HOME}'}", "services.dreamer.environment.A"),
                                          ("environment: {A: 'x$HOME'}", "services.dreamer.environment.A"),
                                          ("command: ['sh', '-c', 'echo ${FORGEJO_TOKEN}']", "services.dreamer.command[2]"),
                                          ("command: echo $X", "services.dreamer.command"),
                                          ("working_dir: /${D}", "services.dreamer.working_dir")])
def test_interpolation_is_refused(tmp_path, where, value):
    why = refused(tmp_path, f"""\
        services:
          dreamer:
            image: python:3.12-slim
            {where}
        """)
    assert why.startswith(value) and "interpolation" in why


def test_interpolation_in_the_image_is_refused(tmp_path):
    assert "interpolation" in refused(tmp_path, "services: {dreamer: {image: 'x/${TAG}'}}")


@pytest.mark.parametrize("name, why", [("API_TOKEN", "looks like a credential"), ("DB_PASSWORD", "looks like a credential"),
                                       ("SIGNING_KEY", "looks like a credential"), ("LD_PRELOAD", "not allowed"),
                                       ("WUJI_URL", "not allowed"), ("FORGEJO_URL", "not allowed"),
                                       ("lower", "not allowed"), ("DREAM_AGENT", "set by AgentHost")])
def test_environment_names_follow_the_agents_rules(tmp_path, name, why):
    got = refused(tmp_path, f"services: {{dreamer: {{image: 'python:3.12-slim', environment: {{{name}: x}}}}}}")
    assert got.startswith(f"services.dreamer.environment.{name}") and why in got


def test_environment_is_a_map_of_literal_values(tmp_path):
    assert "the list form is not supported" in refused(
        tmp_path, "services: {dreamer: {image: 'python:3.12-slim', environment: ['A=b']}}")
    assert "has no value" in refused(tmp_path, "services: {dreamer: {image: 'python:3.12-slim', environment: {A: null}}}")


def test_missing_dreamer_service_and_invalid_yaml(tmp_path):
    assert "services must include `dreamer`" in refused(tmp_path, "services: {helper: {image: 'x/y:1'}}")
    assert "services must include `dreamer`" in refused(tmp_path, "x-dreamer: {title: T}")
    why = refused(tmp_path, "services:\n  dreamer: [unclosed\n")
    assert why.startswith("compose.yaml is not valid YAML:")
    assert "must be a map" in refused(tmp_path, "- a list\n")
    assert "either image or build" in refused(tmp_path, "services: {dreamer: {command: [x]}}")
    assert "either image or build" in refused(tmp_path, "services: {dreamer: {image: 'a/b:1', build: .}}")


def test_x_dreamer_is_checked(tmp_path):
    base = "services: {dreamer: {image: 'python:3.12-slim'}}\nx-dreamer: "
    assert refused(tmp_path, base + "{title: T, colour: red}").startswith("x-dreamer.colour: not allowed")
    assert parse(tmp_path, base + "{model: false}")["model"] is False
    assert "must be true or false" in refused(tmp_path, base + "{model: maybe}")
    assert "not a duration" in refused(tmp_path, base + "{timeout: soon}")
    assert "at most 60m" in refused(tmp_path, base + "{timeout: 2h}")
    assert "more than 0" in refused(tmp_path, base + "{timeout: 0}")
    assert parse(tmp_path, base + "{timeout: 1m30s}")["timeout"] == 90
    assert parse(tmp_path, base + "{timeout: 45}")["timeout"] == 45
    assert parse(tmp_path, base + "{}")["timeout"] == ah.DREAMER_TIMEOUT and ah.DREAMER_TIMEOUT == 600


def test_the_build_stays_inside_the_dreamers_folder(tmp_path):
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "Dockerfile").write_text("FROM scratch\n")
    assert "is outside the Dreamer's folder" in refused(tmp_path, "services: {dreamer: {build: ../outside}}")
    assert "is outside the Dreamer's folder" in refused(tmp_path, "services: {dreamer: {build: /etc}}")
    assert "is outside the Dreamer's folder" in refused(
        tmp_path, "services: {dreamer: {build: {context: ., dockerfile: ../outside/Dockerfile}}}")
    (tmp_path / "x").mkdir(exist_ok=True)
    (tmp_path / "x" / "escape").symlink_to(tmp_path / "outside")
    assert "is outside the Dreamer's folder" in refused(tmp_path, "services: {dreamer: {build: escape}}")
    assert refused(tmp_path, "services: {dreamer: {build: {context: ., args: {A: b}}}}").startswith(
        "services.dreamer.build.args: not allowed")
    assert "is not a file" in refused(tmp_path, "services: {dreamer: {build: {context: ., dockerfile: Nope}}}")
    sub = parse(tmp_path, "services: {dreamer: {build: {context: img, dockerfile: Containerfile}}}",
                files={"img/Containerfile": "FROM scratch\n"})
    assert sub["services"]["dreamer"]["build"]["dockerfile"] == "Containerfile"


def test_the_content_hash_follows_the_folder(tmp_path):
    a = parse(tmp_path, COMPOSE.format(title="A"))["services"]["dreamer"]["build"]["tag"]
    assert parse(tmp_path, COMPOSE.format(title="A"))["services"]["dreamer"]["build"]["tag"] == a
    (tmp_path / "x" / "x.py").write_text("print('changed')\n")
    assert ah.parse_dreamer(tmp_path / "x")["services"]["dreamer"]["build"]["tag"] != a


def test_folder_names(tmp_path):
    assert "like an agent's" in refused(tmp_path, COMPOSE.format(title="X"), name="Bad_Name")
    assert "reserved" in refused(tmp_path, COMPOSE.format(title="X"), name="bedtime")
    (tmp_path / "empty").mkdir()
    with pytest.raises(ah.Invalid, match="no compose.yaml"):
        ah.parse_dreamer(tmp_path / "empty")


def test_reload_lists_every_folder_and_why_one_is_refused(world, tmp_path, monkeypatch):
    c = world["client"]
    root = tmp_path / "dreamers"
    monkeypatch.setattr(ah, "DREAMERS_DIR", root)
    folder(root, "activity")
    folder(root, "evil", "services: {dreamer: {image: 'x/y:1', volumes: ['/var/run/docker.sock:/s']}}")
    folder(root, ".hidden")
    (root / "README.md").write_text("not a folder\n")
    r = c.post("/dreamers/reload", headers=H).json()
    assert [x["name"] for x in r["dreamers"]] == ["activity", "evil"] and r["dir"] == str(root)
    assert r["dreamers"][0]["error"] is None and r["dreamers"][0]["timeout"] == 600
    assert r["dreamers"][1]["error"].startswith("services.dreamer.volumes: not allowed")
    assert c.post("/dreamers/reload").status_code == 401  # the same token as every endpoint
    add(c, "nw70")
    r = c.put("/agents/nw70/dreamers", json={"on": ["evil"]}, headers=H)
    assert r.status_code == 422 and "services.dreamer.volumes: not allowed" in r.text
    r = c.put("/agents/nw70/dreamers", json={"on": ["nope"]}, headers=H)
    assert r.status_code == 422 and "no such folder" in r.text
    assert c.put("/agents/nw70/dreamers", json={"on": ["activity"]}, headers=H).status_code == 200
    v = c.get("/agents/nw70", headers=H).json()["dreamers"]
    assert v[0] == {"name": "activity", "title": "Activity", "on": True, "state": "ok"}
    assert v[1]["name"] == "evil" and v[1]["on"] is False and v[1]["state"] == "invalid"
    assert v[1]["error"].startswith("services.dreamer.volumes: not allowed")
    # Adding a Dreamer needs no change here: a folder and a Reload.
    folder(root, "second")
    assert "second" not in [x["name"] for x in c.get("/dreamers", headers=H).json()["dreamers"]]
    assert "second" in [x["name"] for x in c.post("/dreamers/reload", headers=H).json()["dreamers"]]
    # One that is on and goes away is shown as missing, and can still be turned off.
    shutil.rmtree(root / "activity")
    c.post("/dreamers/reload", headers=H)
    v = c.get("/agents/nw70", headers=H).json()["dreamers"]
    assert {"name": "activity", "title": "activity", "on": True, "state": "missing"} in v
    assert c.put("/agents/nw70/dreamers", json={"on": ["activity"]}, headers=H).status_code == 200  # may stay on
    assert c.put("/agents/nw70/dreamers", json={"on": []}, headers=H).json()["dreamers"][-1]["name"] == "second"


def test_a_missing_dreamers_folder_is_shown(world, tmp_path, monkeypatch):
    monkeypatch.setattr(ah, "DREAMERS_DIR", tmp_path / "nope")
    r = world["client"].post("/dreamers/reload", headers=H).json()
    assert r["dreamers"] == [] and "can't read" in r["error"] and "AGENTHOST_DREAMERS_DIR" in r["error"]


def test_changing_the_selection_never_recreates_the_container(world, tmp_path, monkeypatch):
    c, dk = world["client"], world["docker"]
    root = tmp_path / "dreamers"
    monkeypatch.setattr(ah, "DREAMERS_DIR", root)
    folder(root, "activity")
    ah.load_dreamers()
    add(c, "nw71")
    env = ah.container_env("nw71")
    dk.events.clear()
    assert c.put("/agents/nw71/dreamers", json={"on": ["activity"]}, headers=H).status_code == 200
    assert ah.state["nw71"]["dreamers"] == ["activity"]
    assert dk.events == [] and ah.container_env("nw71") == env  # the config hash is made from env, image, limits
    assert on_disk("nw71")["dreamers"] == ["activity"]


# --- The runner ---------------------------------------------------------------------


def snapshot_lines(dreamy, n) -> int:
    return len((dreamy["vols"] / n / "mlflow" / "traces.jsonl").read_text().splitlines())


def test_a_dreamer_writes_its_file_next_to_bedtime(dreamers):
    """Turn activity on and Dream now: <id>/activity.md is committed in the same commit as bedtime.md, which says
    `activity: ok`, and the agent page says so too. It ran on this dream's snapshot, with DREAM_* in its env."""
    c, fj, ml, fake = dreamers["client"], dreamers["forgejo"], dreamers["mlflow"], dreamers["fake"]
    add(c, "nw72")
    ml.add("nw72", T0 - timedelta(hours=1))
    ml.add("nw72", T0 - timedelta(minutes=30))
    seen = {}

    def activity(env):
        seen.update(env)
        return 0, {"dream.md": f"# Activity\n\n{snapshot_lines(dreamers, env['DREAM_AGENT'])} model calls\n".encode()}
    dreamers["parts"]["activity"] = activity
    folder(dreamers["root"], "activity")
    turn_on(c, "nw72", ["activity"])
    last = dream_now(c, "nw72")
    assert last["state"] == "ok", last
    assert last["dreamers"] == {"activity": "ok"}
    assert "recorded 2026-12-31T041200Z/bedtime.md, activity.md in dreams/nw72" in last["detail"]
    assert "dreamers: activity: ok" in last["detail"]
    (commit,) = fj.repos["nw72"]["commits"]
    assert commit["files"] == ["2026-12-31T041200Z/bedtime.md", "2026-12-31T041200Z/activity.md"]
    assert fj.repos["nw72"]["files"]["2026-12-31T041200Z/activity.md"] == b"# Activity\n\n2 model calls\n"
    md = recorded(fj, "nw72")["2026-12-31T041200Z/bedtime.md"]
    assert "## Dreamers\n\n- activity: ok (`activity.md`)\n" in md
    assert seen == {"LEVEL": "brief", "DREAM_AGENT": "nw72", "DREAM_FROM": "2026-12-30T04:12:00Z",
                    "DREAM_TO": "2026-12-31T04:12:00Z"}
    (b,) = fake.built
    assert b["path"] == str((dreamers["root"] / "activity").resolve()) and b["dockerfile"] == "Dockerfile"
    assert b["tag"].startswith("ahtest/dreamer-activity:") and b["labels"]["ahtest.dreamer"] == "activity"
    # Everything the run made is gone.
    assert fake.removed == ["ahtest-nw72_dreamer_activity_dreamer"]
    # The second dream reuses the image, and builds again only when the folder changes (after a Reload).
    dream_now(c, "nw72")
    assert len(fake.built) == 1
    (dreamers["root"] / "activity" / "x.py").write_text("print('new')\n")
    dreamers["clock"][0] = T0 + timedelta(hours=1)
    last = dream_now(c, "nw72")
    assert last["dreamers"] == {"activity": "failed: its folder changed since the dreamers were read: press Reload "
                                            "dreamers"}
    c.post("/dreamers/reload", headers=H)
    dreamers["clock"][0] = T0 + timedelta(hours=2)
    assert dream_now(c, "nw72")["dreamers"] == {"activity": "ok"} and len(fake.built) == 2
    ui = TestClient(ah.app, base_url="https://testserver")
    ui.post("/ui/login", data={"token": "t" * 32})
    page = ui.get("/ui/agents/nw72").text
    assert "activity: ok" in page and 'name="on" value="activity" checked' in page


def test_every_way_a_dreamer_can_fail_is_recorded_and_nothing_of_it_committed(dreamers, monkeypatch):
    """Eight Dreamers in one dream, all at once: one good, one with nothing to say, and six that fail, each
    for its own reason; plus one turned on that is gone from the folder. Only the good one's file is committed."""
    c, fj, fake = dreamers["client"], dreamers["forgejo"], dreamers["fake"]
    monkeypatch.setattr(ah, "DREAMER_OUTPUT_MAX_KB", 4)
    add(c, "nw73")
    token = ah.state["nw73"]["forgejo"]["token"]
    parts = {"good": lambda env: (0, {"dream.md": "fine ✓\n".encode()}),
             "quiet": lambda env: (0, {}),
             "crash": lambda env: (3, {"dream.md": b"half"}),
             "hang": lambda env: None,
             "two": lambda env: (0, {"dream.md": b"a", "notes.txt": b"b"}),
             "nested": lambda env: (0, {"sub": None, "sub/dream.md": b"a"}),
             "latin1": lambda env: (0, {"dream.md": "café".encode("latin-1")}),
             "big": lambda env: (0, {"dream.md": b"x" * 5000}),
             "huge": lambda env: (0, {"dream.md": b"x" * 200_000}),
             "leaky": lambda env: (0, {"dream.md": f"the token is {token}\n".encode()})}
    dreamers["parts"].update(parts)
    for k in [*parts, "gone"]:
        folder(dreamers["root"], k)
    turn_on(c, "nw73", [*parts, "gone"])
    shutil.rmtree(dreamers["root"] / "gone")
    c.post("/dreamers/reload", headers=H)
    last = dream_now(c, "nw73")
    assert last["state"] == "ok", last
    assert last["dreamers"] == {
        "big": "failed: /out/dream.md is 4.9 KB, over 4 KB (AGENTHOST_DREAMER_OUTPUT_MAX_KB)",
        "crash": "failed: it exited with 3",
        "gone": "skipped: missing",
        "good": "ok",
        "hang": "failed: stopped at its time limit (10m)",
        "huge": "failed: it wrote more than 4 KB (AGENTHOST_DREAMER_OUTPUT_MAX_KB)",
        "latin1": "failed: /out/dream.md is not valid UTF-8 text",
        "leaky": "failed: /out/dream.md holds a credential AgentHost holds for this agent",
        "nested": "failed: it wrote sub, sub/dream.md: a Dreamer writes exactly one file, /out/dream.md",
        "quiet": "nothing",
        "two": "failed: it wrote dream.md, notes.txt: a Dreamer writes exactly one file, /out/dream.md"}
    (commit,) = fj.repos["nw73"]["commits"]
    assert commit["files"] == ["2026-12-31T041200Z/bedtime.md", "2026-12-31T041200Z/good.md"]
    md = recorded(fj, "nw73")["2026-12-31T041200Z/bedtime.md"]
    assert "- good: ok (`good.md`)\n" in md and "- quiet: nothing\n" in md and "- gone: skipped: missing\n" in md
    assert "- crash: failed: it exited with 3\n" in md and token not in md
    assert fake.killed == ["ahtest-nw73_dreamer_hang_dreamer"]
    assert sorted(fake.removed) == sorted(f"ahtest-nw73_dreamer_{k}_dreamer" for k in parts)
    assert fake.most > 1 and fake.most <= ah.DREAMERS_PARALLEL  # in parallel, within the limit
    assert ah.state["nw73"]["dream"]["to"] == "2026-12-31T04:12:00Z"  # failed Dreamers don't fail the dream


def test_an_invalid_dreamer_that_is_on_is_skipped(dreamers):
    c, root = dreamers["client"], dreamers["root"]
    add(c, "nw74")
    folder(root, "drifted")
    turn_on(c, "nw74", ["drifted"])
    (root / "drifted" / "compose.yaml").write_text("services: {dreamer: {image: 'a/b:1', privileged: true}}\n")
    c.post("/dreamers/reload", headers=H)
    last = dream_now(c, "nw74")
    assert last["dreamers"] == {"drifted": "skipped: invalid (services.dreamer.privileged: not allowed. A Dreamer's "
                                           "services may only have image, build, command, entrypoint, working_dir, "
                                           "environment; AgentHost sets everything else)"}
    assert dreamers["fake"].created == []


def test_the_template_is_applied_to_every_service(dreamers):
    """Every container a Dreamer gets: uid 1000, no capabilities, no new privileges, a read-only root, the limits,
    no restart, on the run's own internal network under its service name, no credential. Only `dreamer` has
    mounts, and they are volumes: the snapshot read-only and /out. No host path anywhere."""
    c, fake = dreamers["client"], dreamers["fake"]
    add(c, "nw75")
    folder(dreamers["root"], "pair", """\
        services:
          dreamer:
            build: .
            command: python /app/x.py
            environment: {CLASSIFIER: "http://helper:80"}
          helper:
            image: example/classifier:1.2
        """)
    dreamers["parts"]["pair"] = lambda env: (0, {"dream.md": b"ok\n"})
    turn_on(c, "nw75", ["pair"])
    assert dream_now(c, "nw75")["dreamers"] == {"pair": "ok"}
    run = "ahtest-nw75_dreamer_pair"
    assert fake.nets == [(run, {"driver": "bridge", "internal": True,
                                    "labels": {"ahtest.managed": "true", "ahtest.name": "nw75", "ahtest.job": "dreamer",
                                               "ahtest.dreamer": "pair"}})]
    assert fake.pulled == ["example/classifier:1.2"]
    ((job, volume, mount, script, env, tarball, labels),) = dreamers["prepared"]  # makes /out, empty
    assert (job, volume, mount, env, tarball) == ("dreamer-out", f"{run}_out", "/out", {"OUT": "/out"}, None)
    assert script == 'set -eu; chmod 0777 "$OUT"' and labels == fake.nets[0][1]["labels"]
    helper, main = fake.created  # the helper first, so it is up when `dreamer` starts
    assert fake.started == [f"{run}_helper", f"{run}_dreamer"]
    secrets = ah.credentials(ah.state["nw75"])
    for ct in (helper, main):
        kw = ct.kw
        assert kw["user"] == "1000:1000" and kw["cap_drop"] == ["ALL"] and kw["privileged"] is False
        assert kw["security_opt"] == ["no-new-privileges"] and kw["read_only"] is True
        assert kw["tmpfs"] == {"/tmp": "size=64m,mode=1777"} and kw["restart_policy"] == {"Name": "no"}
        assert kw["network"] == run and kw["networking_config"] == {run: {"Aliases": [ct.svc]}}
        assert kw["nano_cpus"] == int(ah.DREAMER_CPUS * 1e9) and kw["pids_limit"] == ah.DREAMER_PIDS_LIMIT
        assert kw["mem_limit"] == kw["memswap_limit"] == f"{ah.DREAMER_MEMORY_MB}m"
        allowed = {"name", "hostname", "command", "entrypoint", "working_dir", "environment", "labels", "user",
                   "privileged", "cap_drop", "security_opt", "read_only", "tmpfs", "volumes", "network",
                   "networking_config", "nano_cpus", "mem_limit", "memswap_limit", "pids_limit", "restart_policy"}
        assert set(kw) == allowed, set(kw) - allowed  # nothing else: no ports, devices, binds, network_mode …
        assert not any(v in json.dumps(kw["environment"]) for v in secrets)
        assert all(not str(src).startswith("/") for src in kw["volumes"])  # named volumes only, never a host path
    assert helper.kw["volumes"] == {} and helper.image == "sha256:example/classifier:1.2"
    assert main.kw["volumes"] == {"ahtest-nw75-snapshot": {"bind": "/snapshot", "mode": "ro"},
                                  f"{run}_out": {"bind": "/out", "mode": "rw"}}
    assert main.kw["command"] == ["python", "/app/x.py"] and main.kw["environment"]["CLASSIFIER"] == "http://helper:80"
    assert "DREAM_AGENT" not in helper.kw["environment"]
    assert fake.connected == [] and not any(k.startswith("WUJI_") for k in main.kw["environment"])  # no model: no wuji


@pytest.mark.parametrize("ref", ["northworld/dreamers:local", "docker.io/northworld/dreamers:local",
                                 "example/anything:local", "northworld/dreamers:1.0", "northworld-rookery",
                                 "northworld/dreamers@sha256:" + "0" * 64])
def test_a_missing_local_image_fails_the_dreamer_and_is_never_pulled(dreamers, ref):
    """An image built on this machine (tagged :local, or named as Northworld's compose file names what it builds)
    is never pulled: on Docker Hub, where Northworld owns no namespace, that name could be anyone's image, run with
    the agent's snapshot. A missing one fails only that Dreamer, saying how to build it."""
    c, fake = dreamers["client"], dreamers["fake"]
    add(c, "nw77")
    folder(dreamers["root"], "blunders", f"services: {{dreamer: {{image: '{ref}'}}}}")
    folder(dreamers["root"], "activity")
    dreamers["parts"]["blunders"] = dreamers["parts"]["activity"] = lambda env: (0, {"dream.md": b"ok\n"})
    c.post("/dreamers/reload", headers=H)
    turn_on(c, "nw77", ["blunders", "activity"])
    assert dream_now(c, "nw77")["dreamers"] == {
        "activity": "ok",
        "blunders": f"failed: its image {ref} isn't built, and AgentHost never pulls an image that is built here: "
                    "run `just update`"}
    assert fake.pulled == [] and not [ct for ct in fake.created if ct.image == f"sha256:{ref}"]
    fake.images_here.add(ref)  # once it's built, it runs
    dreamers["clock"][0] = T0 + timedelta(hours=1)
    assert dream_now(c, "nw77")["dreamers"] == {"activity": "ok", "blunders": "ok"} and fake.pulled == []


@pytest.mark.parametrize("ref", ["python:3.12-slim", "example/classifier:1.2", "example/northworld:local-ish",
                                 "ghcr.io/northworld/dreamers:local-1", "notnorthworld/x:1"])
def test_only_local_names_are_never_pulled(ref):
    assert not ah.local_only(ref)


def test_ui_dreamers_page_and_toggle(dreamers):
    c, root = dreamers["client"], dreamers["root"]
    folder(root, "activity")
    folder(root, "evil", "services: {dreamer: {image: 'x/y:1', cap_add: [SYS_ADMIN]}}")
    add(c, "nw76")
    ui = TestClient(ah.app, base_url="https://testserver")
    ui.post("/ui/login", data={"token": "t" * 32})
    assert "No Dreamers in the folder." in ui.get("/ui/dreamers").text
    page = ui.post("/ui/dreamers/reload").text
    assert "Dreamers read again" in page and "<b>activity</b>" in page and "services.dreamer.cap_add: not allowed" in page
    assert 'href="/ui/dreamers">Dreamers</a>' in page
    page = ui.get("/ui/agents/nw76").text
    assert 'name="on" value="activity">' in page and 'value="evil" disabled>' in page
    r = ui.post("/ui/agents/nw76/dreamers", data={"on": ["activity"]})
    assert "Dreamers saved." in r.text and ah.state["nw76"]["dreamers"] == ["activity"]
    assert 'name="on" value="activity" checked>' in r.text
    r = ui.post("/ui/agents/nw76/dreamers", data={"on": ["evil"]})
    assert r.status_code == 422 and "cap_add: not allowed" in r.text and ah.state["nw76"]["dreamers"] == ["activity"]
    assert "nw76" in ui.get("/ui/dreamers").text  # On for
    assert ui.post("/ui/agents/nw76/dreamers", data={}).status_code == 200 and ah.state["nw76"]["dreamers"] == []


def test_out_is_made_by_a_one_shot_container_with_no_files(monkeypatch):
    """/out's preparation is volume_job with nothing put in: root with no capabilities and no network, the new
    volume alone, labelled like the run so a run cut short is cleaned up."""
    from unittest import mock
    dk = mock.MagicMock()
    dk.containers.create.return_value.wait.return_value = {"StatusCode": 0}
    monkeypatch.setattr(ah, "dk", dk)
    monkeypatch.setattr(ah, "build", lambda: mock.Mock(id="img-1"))
    labels = {"ahtest.managed": "true", "ahtest.job": "dreamer"}
    ah.volume_job("nwo", "dreamer-out", "v_out", "/out", ah.OUT_SCRIPT, {"OUT": "/out"}, None, 0, labels=labels)
    dk.volumes.create.assert_called_once_with("v_out", labels=labels)
    (img,), kw = dk.containers.create.call_args
    assert kw["network_disabled"] is True and kw["cap_drop"] == ["ALL"] and kw["volumes"] == {
        "v_out": {"bind": "/out", "mode": "rw"}}
    dk.containers.create.return_value.put_archive.assert_not_called()
    dk.containers.create.return_value.remove.assert_called_once_with(force=True)
