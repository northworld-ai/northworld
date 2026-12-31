# SPDX-License-Identifier: AGPL-3.0-only
"""Golden files: what AgentHost does today, byte for byte, so a change that should change nothing can show it didn't.

Each test makes something AgentHost makes, from a fixed state and clock, and compares it with its file in
tests/golden/:
  * containers/: every Docker call that run(), the one-shot jobs (SSH key, home listing, volume_job) and a
    Dreamer's run make, with every option. These are the security core: a changed option fails, by name.
  * api/: the answers of GET /agents, /agents/{name}, /heartbeat and /dreamers.
  * ui/: the HTML of the agent list, an agent's page, the add form (with an error), the Dreamers page and
    the help page.
  * state/: agents.json and dreamer-tokens.json, as bytes, after an add, a stop and a dream.

A golden changes only on purpose: `GOLDEN_UPDATE=1 pytest tests/test_golden.py` writes the files again from
the code as it is; then read the diff before committing it.

No Docker daemon: Docker is RecordingDocker below, and the rest is the fakes of test_setup.py, test_bedtime.py,
test_dreamers.py and test_model_dreamers.py.
"""
import base64
import difflib
import hashlib
import io
import json
import os
import tarfile
from datetime import timedelta
from pathlib import Path

import pytest

from test_bedtime import T0, dream_now, dreamy  # noqa: F401
from test_dreamers import dreamers, folder, turn_on  # noqa: F401
from test_model_dreamers import SUMMARY, modelled  # noqa: F401
from test_setup import H, TestClient, ah, wait_step, world  # noqa: F401

GOLDEN = Path(__file__).parent / "golden"
UPDATE = os.environ.get("GOLDEN_UPDATE") == "1"


# --- Comparing with a golden file -------------------------------------------------------
def differences(want, got, where="") -> list[str]:
    """Every place `got` differs from `want`, as `path: was …, now …` (a dict key or a list index per step)."""
    if isinstance(want, dict) and isinstance(got, dict):
        out = []
        for k in sorted(set(want) | set(got)):
            at = f"{where}{'.' if where and not where.endswith(' ') else ''}{k}"
            if k not in got:
                out.append(f"{at}: gone (was {json.dumps(want[k])})")
            elif k not in want:
                out.append(f"{at}: new ({json.dumps(got[k])})")
            else:
                out += differences(want[k], got[k], at)
        return out
    if isinstance(want, list) and isinstance(got, list):
        out = []
        for i in range(max(len(want), len(got))):
            label = (want[i] if i < len(want) else got[i])
            label = f"[{i}] {label['call']}" if isinstance(label, dict) and "call" in label else f"[{i}]"
            at = f"{where} {label}".strip()
            if i >= len(got):
                out.append(f"{at}: gone")
            elif i >= len(want):
                out.append(f"{at}: new ({json.dumps(got[i])})")
            else:
                out += differences(want[i], got[i], at + " " if isinstance(want[i], dict) else at)
        return out
    return [] if want == got else [f"{where.rstrip()}: was {json.dumps(want)}, now {json.dumps(got)}"]


def golden_json(name: str, got):
    """`got` (made JSON-plain) is what tests/golden/<name> holds; else fail naming every key that changed."""
    got = json.loads(json.dumps(got))
    path = GOLDEN / name
    if UPDATE:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(got, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        return
    diffs = differences(json.loads(path.read_text(encoding="utf-8")), got)
    assert not diffs, f"golden/{name} changed:\n  " + "\n  ".join(diffs[:60])


def golden_bytes(name: str, got: bytes):
    """`got` is, byte for byte, what tests/golden/<name> holds; else fail with a diff of the lines."""
    path = GOLDEN / name
    if UPDATE:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(got)
        return
    want = path.read_bytes()
    if got != want:
        lines = lambda b: b.decode(errors="replace").replace("><", ">\n<").splitlines()  # HTML: a tag a line
        diff = difflib.unified_diff(lines(want), lines(got),
                                    f"golden/{name}", "now", n=2, lineterm="")
        raise AssertionError(f"golden/{name} changed:\n" + "\n".join(list(diff)[:80]))


# --- Docker, recorded -------------------------------------------------------------------
AGENT_IMAGE_ID = "sha256:agent-image"


def tar_summary(f) -> list[dict]:
    """What a tar put into a container holds: each member's name, type, size, mode and owner (not its data),
    and a tar inside it the same way."""
    with tarfile.open(fileobj=io.BytesIO(f.read() if hasattr(f, "read") else f)) as t:
        return [{"name": m.name, "type": m.type.decode(), "size": m.size, "mode": oct(m.mode), "uid": m.uid,
                 "gid": m.gid, "mtime": m.mtime,
                 **({"members": tar_summary(t.extractfile(m))} if m.name.endswith(".tar") else {})} for m in t]


class RecordingDocker:
    """docker.from_env(), recording every call AgentHost makes on it, in order, with every argument. What it
    answers is fixed: containers exit 0 and print `output[job]`, images and networks have fixed IDs."""
    def __init__(self, output: dict | None = None, volumes: tuple = ()):
        self.calls, self.output, self.have_volumes = [], output or {}, set(volumes)
        rec = self

        def call(what, /, *args, **kwargs):
            rec.calls.append({"call": what, "args": list(args), "kwargs": kwargs})

        class Container:
            def __init__(self, name):
                self.name, self.id = name, f"id-{name}"

            def start(self):
                call(f"container({self.name}).start")

            def wait(self, timeout=None):
                call(f"container({self.name}).wait", timeout=timeout)
                return {"StatusCode": 0}

            def logs(self, **kw):
                call(f"container({self.name}).logs", **kw)
                return b""

            def put_archive(self, path, data):
                call(f"container({self.name}).put_archive", path, tar_summary(data))
                return True

            def get_archive(self, path):
                call(f"container({self.name}).get_archive", path)
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode="w") as t:
                    info = tarfile.TarInfo("out")
                    info.type = tarfile.DIRTYPE
                    t.addfile(info)
                return iter([buf.getvalue()]), {}

            def kill(self):
                call(f"container({self.name}).kill")

            def remove(self, **kw):
                call(f"container({self.name}).remove", **kw)

        def container_name(kw):
            return kw.get("name") or kw["labels"].get(f"{ah.PREFIX}.job", "?")

        class Containers:
            def create(self, image, **kw):
                call("containers.create", image, **kw)
                return Container(container_name(kw))

            def run(self, image, **kw):
                call("containers.run", image, **kw)
                return rec.output.get(kw["labels"].get(f"{ah.PREFIX}.job"), b"")

            def list(self, **kw):
                call("containers.list", **kw)
                return []

        class Volume:
            def __init__(self, name):
                self.name = name

            def remove(self, **kw):
                call(f"volume({self.name}).remove", **kw)

        class Volumes:
            def create(self, name, **kw):
                call("volumes.create", name, **kw)
                return Volume(name)

            def get(self, name):
                call("volumes.get", name)
                if name not in rec.have_volumes:
                    raise ah.NotFound(name)
                return Volume(name)

            def list(self, **kw):
                call("volumes.list", **kw)
                return []

        class Network:
            def __init__(self, name):
                self.name, self.id = name, f"net-{name}"

            def connect(self, c, **kw):
                call(f"network({self.name}).connect", c.name, **kw)

        class Networks:
            def create(self, name, **kw):
                call("networks.create", name, **kw)
                return Network(name)

            def get(self, name):
                call("networks.get", name)
                return Network(name)

            def list(self, **kw):
                call("networks.list", **kw)
                return []

        class Api:
            def create_endpoint_config(self, **kw):
                call("api.create_endpoint_config", **kw)
                return {"Aliases": kw.get("aliases")}

        self.containers, self.volumes, self.networks, self.api = Containers(), Volumes(), Networks(), Api()


# A fixed agent, as AgentHost keeps it once it is set up: what the container templates are made from.
AGENT = {
    "spec": {"name": "golden1", "env": {"FOO": "bar", "GREETING": "hello world"}, "cpus": 0.5, "memory_mb": 256,
             "harness": "claude", "model": "claude-sonnet-5-5"},
    "secrets": {"MY_SECRET": "sk-golden-secret"},
    "forgejo": {"user": "ahtest-golden1", "email": "ahtest-golden1@noreply.forgejo.test", "token": "fj-golden-token"},
    "ssh_key": None,
    "wuji": {"id": "w-golden1", "token": "wuji-golden-token"},
    "multica": {"email": "runtime-golden1@noreply.multica.test", "token": "mul-golden-token", "token_id": "pat-1"},
    "last_error": None, "setup": {},
}
PUBKEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGoldenGoldenGoldenGoldenGoldenGoldenGolden ahtest-golden1\n"


@pytest.fixture
def docker(monkeypatch):
    """RecordingDocker as AgentHost's Docker, the agent image as built, and AGENT in the state, with fixed
    addresses and tokens for every service."""
    dk = RecordingDocker(output={"ssh-key": PUBKEY.encode(), "home-listing": b"# listing\n"},
                         volumes=("ahtest-golden1-home", "ahtest-golden1-snapshot"))
    monkeypatch.setattr(ah, "dk", dk)
    monkeypatch.setattr(ah, "build", lambda fresh=False: type("Img", (), {"id": AGENT_IMAGE_ID})())
    for k, v in dict(FORGEJO_URL="http://forgejo.test", FORGEJO_SSH_PORT="2222", MULTICA_SERVER_URL="http://multica.test",
                     WUJI_URL="http://wuji.control:8080", WUJI_AGENT_URL="http://wuji.agents:8080",
                     WUJI_ADMIN_TOKEN="wuji-admin", CLAUDE_CODE_OAUTH_TOKEN="sk-ant-golden-login").items():
        monkeypatch.setattr(ah, k, v)
    monkeypatch.setitem(ah.state, "golden1", json.loads(json.dumps(AGENT)))
    monkeypatch.setattr(ah, "container", lambda n: None)
    return dk


# --- Container templates ----------------------------------------------------------------
def test_run_makes_the_agent_container_from_its_template(docker):
    """run(): the agent's two volumes, then its container with every option. A changed option fails here, by name
    (`[2] containers.create kwargs.<option>`), and so does a changed config label: it recreates every agent."""
    ah.run("golden1")
    golden_json("containers/run.json", docker.calls)


def test_run_without_start_makes_the_container_and_leaves_it(docker):
    ah.run("golden1", start=False)
    assert not any(c["call"].endswith(".start") for c in docker.calls)
    golden_json("containers/run-stopped.json", docker.calls)


def test_ssh_key_job(docker):
    assert ah.home_pubkey("golden1") == PUBKEY
    golden_json("containers/ssh-key.json", docker.calls)


def test_home_listing_job(docker):
    assert ah.home_listing_raw("golden1") == b"# listing\n"
    golden_json("containers/home-listing.json", docker.calls)


def test_volume_job_dreams_copy(docker):
    """volume_job, as dreams_copy runs it: the tar goes in at /tmp before the container starts."""
    tarball = io.BytesIO()
    with tarfile.open(fileobj=tarball, mode="w") as t:
        info = tarfile.TarInfo("README.md")
        data = b"# Dreams of golden1\n"
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    ah.dreams_copy("golden1", tarball.getvalue())
    golden_json("containers/volume-job-dreams.json", docker.calls)


def test_volume_job_snapshot(docker, tmp_path):
    """volume_job, as snapshot_write runs it, after removing the last snapshot volume."""
    (tmp_path / "mlflow").mkdir()
    (tmp_path / "mlflow" / "traces.jsonl").write_text('{"a": 1}\n')
    (tmp_path / "bedtime.md").write_text("manifest\n")
    for p in tmp_path.rglob("*"):
        os.utime(p, (0, 0))  # the snapshot's tar keeps them
    ah.snapshot_write("golden1", tmp_path)
    golden_json("containers/volume-job-snapshot.json", docker.calls)


def dreamer_folders(tmp_path) -> dict:
    root = tmp_path / "dreamers"
    folder(root, "activity")
    folder(root, "summary", SUMMARY + "  helper:\n    image: example/classifier:1.2\n    command: serve\n")
    return {n: ah.parse_dreamer(root / n) for n in ("activity", "summary")}


@pytest.mark.parametrize("which", ["activity", "summary"])
def test_dreamer_run(docker, tmp_path, which):
    """dreamer_run and dreamer_container: the run's internal network, /out made by volume_job, each service's
    container (helpers first), a model Dreamer's `dreamer` joined to the agents' network, the wait, its /out,
    and everything removed. `activity` is built and uses no model; `summary` uses one and has a helper."""
    dr = dreamer_folders(tmp_path)[which]
    assert dr["error"] is None, dr["error"]
    images = {svc: f"sha256:{which}-{svc}" for svc in dr["services"]}
    d = {"from": T0 - timedelta(days=1), "to": T0}
    code, out = ah.dreamer_run("golden1", d, dr, images, token="wuji-dreamer-token" if dr["model"] else None)
    assert code == 0 and out
    golden_json(f"containers/dreamer-{which}.json", docker.calls)


def test_a_changed_option_is_named(docker):
    """The comparison names what changed: one option of run()'s template, made different, fails naming it."""
    ah.run("golden1")
    got = json.loads(json.dumps(docker.calls))
    want = json.loads((GOLDEN / "containers/run.json").read_text()) if not UPDATE else got
    create = next(i for i, c in enumerate(got) if c["call"] == "containers.create")
    for option in got[create]["kwargs"]:
        changed = json.loads(json.dumps(got))
        changed[create]["kwargs"][option] = "something else"
        assert [d.split(":")[0] for d in differences(want, changed)] == [f"[{create}] containers.create kwargs.{option}"]
        del changed[create]["kwargs"][option]
        assert differences(want, changed) == [f"[{create}] containers.create kwargs.{option}: gone "
                                              f"(was {json.dumps(want[create]['kwargs'][option])})"]


# --- A fixed Rookery: two agents, one added, given its Dreamers, stopped and dreamt ----------
def fixed_key(n: str) -> str:
    """home_pubkey without Docker or randomness: a fixed key per agent (Forgejo takes each key once)."""
    blob = base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00 " + hashlib.sha256(n.encode()).digest()).decode()
    return f"ssh-ed25519 {blob} ahtest-{n}\n"


class ComposeService:
    """A container of the compose stack AgentHost runs in, as hb_services reads it."""
    def __init__(self, service, status, health=None, restart="unless-stopped"):
        self.name, self.id = f"northworld-{service}-1", f"id-{service}"
        self.labels = {"com.docker.compose.project": "northworld", "com.docker.compose.service": service}
        self.attrs = {"HostConfig": {"RestartPolicy": {"Name": restart}},
                      "State": {"Status": status, **({"Health": {"Status": health}} if health else {})}}


STACK = [ComposeService("forgejo", "running", "healthy"), ComposeService("wuji", "running"),
         ComposeService("mlflow", "restarting"), ComposeService("setup", "exited", restart="no")]


@pytest.fixture
def scene(modelled, monkeypatch):
    """The Rookery after: golden1 and golden2 added, `activity` and `summary` turned on for golden1, golden1
    stopped and dreamt once. Every service is a fake, the clock is T0, and agents.json and dreamer-tokens.json
    are kept as they were after each step."""
    c, mu, ml, fake = (modelled[k] for k in ("client", "multica", "mlflow", "fake"))
    homes = modelled["world_tmp"] / "homes"

    def home_pubkey(n):  # and a home with a few files, for the listing
        for rel, data in (("notes.md", "# Notes\n"), ("src/app/main.py", "print('hi')\n"), (".cache/x", "skipped")):
            (homes / n / rel).parent.mkdir(parents=True, exist_ok=True)
            (homes / n / rel).write_text(data)
        return fixed_key(n)
    monkeypatch.setattr(ah, "home_pubkey", home_pubkey)
    monkeypatch.setattr(ah, "HEARTBEAT_STACK", "northworld")
    real_list = fake.containers.list
    monkeypatch.setattr(fake.containers, "list", lambda **kw: STACK if "com.docker.compose.project=northworld" in
                        str(kw.get("filters")) else real_list(**kw))
    folder(modelled["root"], "activity")
    folder(modelled["root"], "summary", SUMMARY)
    modelled["parts"].update(activity=lambda env: (0, {"dream.md": b"# Activity\n\n2 model calls.\n"}),
                             summary=lambda env: (0, {"dream.md": b"# Summary\n\nIt fixed the build.\n"}))
    disk = {}

    def keep(step):
        tokens = ah.dreamer_tokens_file()
        disk[step] = {"agents.json": ah.STATE.read_bytes(),
                      "dreamer-tokens.json": tokens.read_bytes() if tokens.exists() else None}

    for n, body in (("golden1", {"env": {"FOO": "bar"}, "secrets": {"MY_SECRET": "sk-golden-secret"}}),
                    ("golden2", {"harness": "opencode"})):
        mu.runtimes.append((f"agenthost-{n}", body.get("harness", "claude")))
        r = c.post("/agents", json={"name": n, "cpus": 0.5, "memory_mb": 256, **body}, headers=H)
        assert r.status_code == 201, r.text
        wait_step(n, "multica_agent", "done")
        ah.workers[n].join(5)
    keep("add")
    turn_on(c, "golden1", ["activity", "summary"])
    keep("dreamers")
    assert c.post("/agents/golden1/stop", headers=H).status_code == 200
    keep("stop")
    ml.add("golden1", T0 - timedelta(hours=2), tool="Bash")
    ml.add("golden1", T0 - timedelta(hours=1), tool="Edit")
    assert dream_now(c, "golden1")["state"] == "ok"
    keep("dream")
    yield {**modelled, "disk": disk}


def plain(text: str, scene) -> str:
    """`text` with what differs from run to run (the fakes' ports, the temporary folder) put as fixed names."""
    for url, name in ((ah.FORGEJO_URL, "http://forgejo.test"), (ah.MULTICA_API_URL, "http://multica-api.test"),
                      (ah.MLFLOW_URL, "http://mlflow.test"), (ah.WUJI_URL, "http://wuji.test")):
        text = text.replace(url, name)
    return text.replace(str(scene["root"].parent), "/tmp/golden")


def test_state_files(scene):
    """agents.json and dreamer-tokens.json, byte for byte, after each step."""
    for step, files in scene["disk"].items():
        for name, data in files.items():
            if data is None:
                assert not (GOLDEN / f"state/{step}.{name}").exists() or UPDATE
                continue
            golden_bytes(f"state/{step}.{name}", data)


def test_api_answers(scene):
    c = scene["client"]
    for name, path in (("agents", "/agents"), ("agent", "/agents/golden1"), ("heartbeat", "/heartbeat"),
                       ("dreamers", "/dreamers")):
        r = c.get(path, headers=H)
        assert r.status_code == 200, r.text
        golden_json(f"api/{name}.json", json.loads(plain(r.text, scene)))


def signed_in() -> TestClient:
    ui = TestClient(ah.app, base_url="https://testserver")
    assert ui.post("/ui/login", data={"token": "t" * 32}).status_code == 200
    return ui


def test_ui_pages(scene):
    ui = signed_in()
    pages = {"agents": ui.get("/ui/"), "agent": ui.get("/ui/agents/golden1"), "new": ui.get("/ui/new"),
             "new-error": ui.post("/ui/new", data={"name": "golden3", "cpus": "1", "memory_mb": "256",
                                                   "env": "FOO=bar\nAPI_TOKEN=x", "secrets": "S=1"}),
             "dreamers": ui.get("/ui/dreamers"), "help": ui.get("/ui/dreaming")}
    assert pages["new-error"].status_code == 422 and "looks like a credential" in pages["new-error"].text
    for name, r in pages.items():
        golden_bytes(f"ui/{name}.html", plain(r.text, scene).encode())
