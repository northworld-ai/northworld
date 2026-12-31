# SPDX-License-Identifier: AGPL-3.0-only
"""Against a real Forgejo: AgentHost registers the agent's SSH key, and the agent pushes over SSH; and
the agent's dreams repository, which AgentHost alone can write to and the agent can't even see.

Forgejo is, in this order:
  * FORGEJO_BIN: a forgejo binary (15.x, like the image Northworld ships), run in a temporary
    directory. The key script then runs on this machine with a temporary home, and so does git.
  * Docker: the image FORGEJO_IMAGE (default codeberg.org/forgejo/forgejo:15-rootless) on the agents'
    network. The key pair is made by AgentHost's own one-shot container in a real home volume, and
    git runs in a container of the stand-in agent image (tests/image) with that volume.
Without either, these tests are skipped.
"""
import base64
import json
import os
import secrets
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import pytest

from fakes import H, TestClient, ah, docker  # without a Docker daemon, only the FORGEJO_BIN mode can run
from agenthost.dreams import snapshot  # noqa: E402

FORGEJO_IMAGE = os.environ.get("FORGEJO_IMAGE", "codeberg.org/forgejo/forgejo:15-rootless")
ROOT_PASSWORD = "Root-" + secrets.token_hex(8)


def docker_ok() -> bool:
    try:
        return bool(docker.from_env().ping())
    except Exception:  # noqa: BLE001 - no daemon, no socket, no permission
        return False


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def api(base, method, path, token, body=None):
    req = urllib.request.Request(f"{base}/api/v1{path}", method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"token {token}"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read() or b"null")


def wait_up(url, seconds=180):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/api/v1/version", timeout=5) as r:
                return json.loads(r.read())["version"]
        except (OSError, ValueError):
            time.sleep(1)
    raise RuntimeError(f"Forgejo at {url} did not come up")


class BinaryForgejo:
    """forgejo web from FORGEJO_BIN, its key script and git on this machine."""
    def __init__(self, binary, tmp: Path):
        self.tmp, self.http, self.ssh = tmp, free_port(), free_port()
        work = tmp / "forgejo"
        (work / "custom" / "conf").mkdir(parents=True)
        self.ini = work / "custom" / "conf" / "app.ini"
        self.ini.write_text(f"""RUN_MODE = prod
WORK_PATH = {work}
[server]
HTTP_ADDR = 127.0.0.1
HTTP_PORT = {self.http}
ROOT_URL = http://127.0.0.1:{self.http}/
START_SSH_SERVER = true
SSH_LISTEN_HOST = 127.0.0.1
SSH_PORT = {self.ssh}
SSH_LISTEN_PORT = {self.ssh}
SSH_DOMAIN = 127.0.0.1
BUILTIN_SSH_SERVER_USER = git
[database]
DB_TYPE = sqlite3
PATH = {work}/data/forgejo.db
[security]
INSTALL_LOCK = true
[service]
DISABLE_REGISTRATION = true
[log]
LEVEL = Warn
""")
        self.cli = [binary, "--work-path", str(work), "--config", str(self.ini)]
        subprocess.run([*self.cli, "migrate"], check=True, capture_output=True)
        subprocess.run([*self.cli, "admin", "user", "create", "--admin", "--username", "root", "--password",
                        ROOT_PASSWORD, "--email", "root@example.com", "--must-change-password=false"],
                       check=True, capture_output=True)
        self.token = subprocess.run([*self.cli, "admin", "user", "generate-access-token", "--username", "root",
                                     "--scopes", "all", "--raw"], check=True, capture_output=True,
                                    text=True).stdout.strip()
        self.proc = subprocess.Popen([*self.cli, "web"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.url = f"http://127.0.0.1:{self.http}"
        self.version = wait_up(self.url)

    def ssh_url(self, repo):
        return f"ssh://git@127.0.0.1:{self.ssh}/{repo}.git"

    def home_pubkey(self, n):
        home = self.home(n)
        return subprocess.run(["sh", "-c", ah.SSH_KEY_SCRIPT], env={"HOME": str(home), "KEY_COMMENT": f"ahtest-{n}",
                                                                    "PATH": "/usr/bin:/bin"},
                              capture_output=True, text=True, check=True).stdout

    def home(self, n):
        h = self.tmp / "homes" / n
        h.mkdir(parents=True, exist_ok=True)
        return h

    def git(self, n, script, **env):
        """Run `script` as the agent: its home, so its own key, and nothing else."""
        home = self.home(n)
        return subprocess.run(["sh", "-c", script], capture_output=True, text=True,
                              env={"HOME": str(home), "PATH": "/usr/bin:/bin", **env,
                                   "GIT_SSH_COMMAND": f"ssh -o StrictHostKeyChecking=accept-new -o IdentitiesOnly=yes "
                                                      f"-o UserKnownHostsFile={home}/.ssh/known_hosts "
                                                      f"-i {home}/.ssh/id_ed25519"})

    def close(self):
        self.proc.terminate()
        self.proc.wait(10)


class DockerForgejo:
    """FORGEJO_IMAGE on the agents' network; keys and git in containers, as in production."""
    name = "ahtest-it-forgejo"

    def __init__(self, tmp: Path):
        self.dk = ah.dk
        ah.IMAGES_DIR = Path(__file__).parent / "image"  # the stand-in agent image: git, ssh, no agent CLIs
        try:
            self.dk.networks.get(ah.NETWORK)
        except docker.errors.NotFound:
            self.dk.networks.create(ah.NETWORK, driver="bridge", labels={ah.LABEL: "true"})
        try:
            self.dk.containers.get(self.name).remove(force=True)
        except docker.errors.NotFound:
            pass
        self.c = self.dk.containers.run(
            FORGEJO_IMAGE, name=self.name, detach=True, network=ah.NETWORK, labels={"ahtest.it": "forgejo"},
            ports={"3000/tcp": ("127.0.0.1", None)},
            environment={"FORGEJO__security__INSTALL_LOCK": "true", "FORGEJO__database__DB_TYPE": "sqlite3",
                         "FORGEJO__server__SSH_DOMAIN": self.name, "FORGEJO__server__SSH_PORT": "2222",
                         "FORGEJO__server__SSH_LISTEN_PORT": "2222",
                         "FORGEJO__server__ROOT_URL": f"http://{self.name}:3000/",
                         "FORGEJO__service__DISABLE_REGISTRATION": "true"})
        self.c.reload()
        port = self.c.attrs["NetworkSettings"]["Ports"]["3000/tcp"][0]["HostPort"]
        self.url = f"http://127.0.0.1:{port}"
        self.version = wait_up(self.url)
        for _ in range(30):  # the web process migrates the database first
            r = self.c.exec_run(["forgejo", "admin", "user", "create", "--admin", "--username", "root", "--password",
                                 ROOT_PASSWORD, "--email", "root@example.com", "--must-change-password=false"])
            if r.exit_code == 0:
                break
            time.sleep(2)
        else:
            raise RuntimeError(f"forgejo admin user create: {r.output.decode(errors='replace')}")
        r = self.c.exec_run(["forgejo", "admin", "user", "generate-access-token", "--username", "root",
                             "--scopes", "all", "--raw"])
        assert r.exit_code == 0, r.output
        self.token = r.output.decode().strip().splitlines()[-1]

    def ssh_url(self, repo):
        return f"ssh://git@{self.name}:2222/{repo}.git"

    def home_pubkey(self, n):
        return ah.home_pubkey(n)  # AgentHost's own: a one-shot container on the home volume

    def git(self, n, script, **env):
        try:
            out = self.dk.containers.run(
                ah.build().id, entrypoint=["sh", "-c", script], user="1000:1000", network=ah.NETWORK, remove=True,
                volumes={ah.vname(n): {"bind": "/home/node", "mode": "rw"}}, stdout=True, stderr=True,
                environment={"HOME": "/home/node", **env,
                             "GIT_SSH_COMMAND": "ssh -o StrictHostKeyChecking=accept-new -o IdentitiesOnly=yes "
                                                "-i /home/node/.ssh/id_ed25519"})
            return subprocess.CompletedProcess(script, 0, out.decode(errors="replace"), "")
        except docker.errors.ContainerError as e:
            return subprocess.CompletedProcess(script, e.exit_status, "", (e.stderr or b"").decode(errors="replace"))

    def close(self):
        self.c.remove(force=True)
        for v in self.dk.volumes.list(filters={"label": f"{ah.LABEL}=true"}):
            if v.name.startswith("ahtest-it"):
                v.remove(force=True)


@pytest.fixture(scope="module")
def forgejo(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("forgejo")
    if not shutil.which("git"):
        pytest.skip("git not installed")
    if binary := os.environ.get("FORGEJO_BIN"):
        if not shutil.which("ssh-keygen"):
            pytest.skip("ssh-keygen not installed")
        fj = BinaryForgejo(binary, tmp)
    elif docker_ok():
        fj = DockerForgejo(tmp)
    else:
        pytest.skip("needs a real Forgejo: set FORGEJO_BIN, or run with a Docker daemon")
    yield fj
    fj.close()


class Running:
    """The agent's container, stubbed: what is tested here happens before it starts."""
    status = "running"

    def stats(self, stream=False):
        return {}

    def remove(self, force=False):
        pass

    def restart(self, timeout=None):
        pass


@pytest.fixture
def agenthost(forgejo, monkeypatch, tmp_path):
    """AgentHost pointed at the real Forgejo, with its dreams organisation (dreams_owner), the copy at /dreams in a
    directory; wuji, Multica and the agent container itself stubbed. Every step is on, as it always is: the team
    step fails (this Forgejo has no agents' team), and says so on the agent, which these tests don't look at."""
    saved = dict(ah.state)
    ah.state.clear()
    running = set()
    copies = tmp_path / "dreams-copies"

    def dreams_copy(name, tarball):  # AgentHost's sync script, on a directory standing in for the volume
        (copies / name).mkdir(parents=True, exist_ok=True)
        (tmp_path / "dreams-in.tar").write_bytes(tarball)
        subprocess.run(["sh", "-c", ah.DREAMS_SYNC_SCRIPT], check=True, env={
            "DREAMS": str(copies / name), "TARBALL": str(tmp_path / "dreams-in.tar"), "PATH": "/usr/bin:/bin"})
    for k, v in dict(STATE=tmp_path / "agents.json", FORGEJO_URL=forgejo.url, FORGEJO_ADMIN_TOKEN=forgejo.token,
                     FORGEJO_TEAM_TOKEN=forgejo.token, FORGEJO_DREAMS_ORG="dreams",
                     FORGEJO_DREAMS_TOKEN=dreams_owner(forgejo), dreams_copy=dreams_copy,
                     WUJI_URL="http://wuji", WUJI_ADMIN_TOKEN="wuji-admin",
                     home_pubkey=forgejo.home_pubkey, wuji_token=lambda n: {"id": n, "token": f"wuji-{n}"},
                     wuji_revoke=lambda n, a: None, run=lambda n, env, start=True: running.add(n),
                     multica_account=lambda n: {"email": f"runtime-{n}@noreply.example", "token": f"mul-{n}",
                                                "token_id": f"pat-{n}"},
                     multica_agent=lambda n: f"{n} in Multica", multica_revoke=lambda n, a: None,
                     container=lambda n: Running() if n in running else None).items():
        monkeypatch.setattr(ah, k, v)
    yield TestClient(ah.app)
    ah.state.clear()
    ah.state.update(saved)


def staging_repo(fj, agent_user) -> str:
    """A private repository, owned by root, that the agent's user may write to."""
    name = "staging-" + secrets.token_hex(3)
    api(fj.url, "POST", "/user/repos", fj.token, {"name": name, "private": True, "auto_init": True})
    api(fj.url, "PUT", f"/repos/root/{name}/collaborators/{agent_user}", fj.token, {"permission": "write"})
    return f"root/{name}"


def test_key_registered_and_ssh_push(forgejo, agenthost):
    c, n = agenthost, "it-richard"
    r = c.post("/agents", json={"name": n, "cpus": 0.5, "memory_mb": 256}, headers=H)
    assert r.status_code == 201, r.text
    user = r.json()["forgejo_user"]
    assert user == f"ahtest-{n}"
    keys = api(forgejo.url, "GET", f"/users/{user}/keys", forgejo.token)
    assert len(keys) == 1 and keys[0]["key"].split()[:2] == ah.state[n]["ssh_key"]["key"].split()
    assert f"SSH key {keys[0]['fingerprint']}" in r.json()["setup"]["steps"][0]["detail"]
    # Restart and Repair reuse the key; a record lost while the key is on Forgejo is not a duplicate.
    for action in ("restart", "repair"):
        assert c.post(f"/agents/{n}/{action}", headers=H).status_code == 200
    ah.state[n]["ssh_key"] = None
    assert c.post(f"/agents/{n}/repair", headers=H).status_code == 200
    assert [k["id"] for k in api(forgejo.url, "GET", f"/users/{user}/keys", forgejo.token)] == [keys[0]["id"]]
    # The agent clones a private repository and pushes a branch, over SSH, with its own key.
    repo = staging_repo(forgejo, user)
    g = forgejo.git(n, 'set -eu; cd "$(mktemp -d)"; git clone -q "$REPO" wc; cd wc; git checkout -qb prax-62-ssh; '
                       'echo ok > pushed.txt; git add pushed.txt; '
                       'git -c user.name=agent -c user.email=agent@example.com commit -qm "over ssh"; '
                       'git push -q origin prax-62-ssh', REPO=forgejo.ssh_url(repo))
    assert g.returncode == 0, g.stdout + g.stderr
    branch = api(forgejo.url, "GET", f"/repos/{repo}/branches/prax-62-ssh", forgejo.token)
    assert branch["commit"]["message"].strip() == "over ssh"
    # Delete takes the key off the user.
    assert c.delete(f"/agents/{n}", headers=H).status_code == 204
    assert api(forgejo.url, "GET", f"/users/{user}/keys", forgejo.token) == []


def test_refused_registration_shows_the_step(forgejo, agenthost, monkeypatch):
    """Forgejo refuses the key: step 1 fails naming the registration and Forgejo's status, without
    a credential, and the container is not started. Repair registers it once Forgejo accepts."""
    c, n = agenthost, "it-refused"
    ah.state[n] = {"spec": {**ah.Spec(name=n, cpus=0.5, memory_mb=256).model_dump(), "harness": "opencode",
                            "model": "wuji/glm-5.3"},
                   "secrets": {}, "forgejo": ah.forgejo_account(n), "ssh_key": None, "wuji": None, "multica": None,
                   "last_error": None, "setup": {}}
    agent_token = ah.state[n]["forgejo"]["token"]
    # Why the entrypoint had to stop: the agent's own token may not add keys (Forgejo 15: 401).
    pub = forgejo.home_pubkey(n).split()[:2]
    with pytest.raises(urllib.error.HTTPError) as e:
        api(forgejo.url, "POST", "/user/keys", agent_token, {"title": "x", "key": " ".join(pub)})
    assert e.value.code == 401
    # A Forgejo admin token that is not an admin's: the admin API refuses.
    monkeypatch.setattr(ah, "FORGEJO_ADMIN_TOKEN", agent_token)
    r = c.post(f"/agents/{n}/repair", headers=H)
    assert r.status_code == 502 and "Forgejo SSH key registration failed (403)" in r.text
    first = c.get(f"/agents/{n}", headers=H).json()["setup"]["steps"][0]
    assert first["state"] == "failed" and first["detail"].startswith("Forgejo SSH key registration failed (403)")
    assert agent_token not in r.text and agent_token not in first["detail"]
    assert api(forgejo.url, "GET", f"/users/ahtest-{n}/keys", forgejo.token) == []
    monkeypatch.setattr(ah, "FORGEJO_ADMIN_TOKEN", forgejo.token)
    r = c.post(f"/agents/{n}/repair", headers=H)
    assert r.status_code == 200 and r.json()["setup"]["steps"][0]["state"] == "done"
    assert len(api(forgejo.url, "GET", f"/users/ahtest-{n}/keys", forgejo.token)) == 1


def dreams_owner(fj) -> str:
    """What Northworld's forgejo-init sets up: a user of its own that owns the private `dreams` organisation
    and nothing else, and its token with only the scopes AgentHost needs. Returns that token."""
    user, password = "ahtest-dreams", "Dreams-" + secrets.token_hex(8)
    try:
        api(fj.url, "POST", "/admin/users", fj.token, {"username": user, "email": "dreams@example.com",
                                                       "password": password, "must_change_password": False})
    except urllib.error.HTTPError as e:
        if e.code != 422:  # made by an earlier test in this module
            raise
        api(fj.url, "PATCH", f"/admin/users/{user}", fj.token, {"password": password, "login_name": user,
                                                                "source_id": 0, "must_change_password": False})
    req = urllib.request.Request(f"{fj.url}/api/v1/users/{user}/tokens", method="POST",
                                 data=json.dumps({"name": "dreams-" + secrets.token_hex(3), "scopes": [
                                     "write:organization", "write:repository", "read:user"]}).encode(),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": ah.basic_auth(user, password)})
    with urllib.request.urlopen(req, timeout=20) as r:
        token = json.loads(r.read())["sha1"]
    try:
        api(fj.url, "POST", "/orgs", token, {"username": "dreams", "visibility": "private"})
    except urllib.error.HTTPError as e:
        if e.code != 422:
            raise
    return token


def test_dreams_repo_only_rookery_can_write(forgejo, agenthost, monkeypatch, tmp_path):
    c, n = agenthost, "it-dreamer"
    token = dreams_owner(forgejo)
    copies = tmp_path / "dreams"

    def dreams_copy(name, tarball):  # AgentHost's sync script, on a directory standing in for the volume
        (copies / name).mkdir(parents=True, exist_ok=True)
        (tmp_path / "in.tar").write_bytes(tarball)
        subprocess.run(["sh", "-c", ah.DREAMS_SYNC_SCRIPT], check=True, env={
            "DREAMS": str(copies / name), "TARBALL": str(tmp_path / "in.tar"), "PATH": "/usr/bin:/bin"})
    monkeypatch.setattr(ah, "FORGEJO_DREAMS_TOKEN", token)
    monkeypatch.setattr(ah, "FORGEJO_DREAMS_ORG", "dreams")
    monkeypatch.setattr(ah, "dreams_copy", dreams_copy)
    r = c.post("/agents", json={"name": n, "cpus": 0.5, "memory_mb": 256}, headers=H)
    assert r.status_code == 201, r.text
    step = {s["step"]: s for s in r.json()["setup"]["steps"]}["dreams"]
    assert step["state"] == "done", step
    repo = api(forgejo.url, "GET", f"/repos/dreams/{n}", forgejo.token)  # as the site admin
    assert repo["private"] and not repo["archived"] and repo["owner"]["login"] == "dreams"
    assert (copies / n / "README.md").read_text() == ah.DREAMS_README.format(name=n)
    # The organisation has its Owners team only, with the dreams user alone in it.
    teams = api(forgejo.url, "GET", "/orgs/dreams/teams", forgejo.token)
    assert [t["name"] for t in teams] == ["Owners"]
    assert [m["login"] for m in api(forgejo.url, "GET", f"/teams/{teams[0]['id']}/members", forgejo.token)] \
        == ["ahtest-dreams"]
    # The agent's own token (every scope), its user in a team like Northworld's `agents` (write, every
    # repository of its organisation), neither sees the repository nor pushes to it, over the API or git.
    agent_user, agent_token = ah.state[n]["forgejo"]["user"], ah.state[n]["forgejo"]["token"]
    try:
        api(forgejo.url, "POST", "/orgs", forgejo.token, {"username": "ahtest-nw", "visibility": "private"})
    except urllib.error.HTTPError as e:
        assert e.code == 422
    team = next((t for t in api(forgejo.url, "GET", "/orgs/ahtest-nw/teams", forgejo.token) if t["name"] == "agents"),
                None) or api(forgejo.url, "POST", "/orgs/ahtest-nw/teams", forgejo.token, {
                    "name": "agents", "permission": "write", "includes_all_repositories": True,
                    "units": ["repo.code", "repo.issues", "repo.pulls"]})
    api(forgejo.url, "PUT", f"/teams/{team['id']}/members/{agent_user}", forgejo.token)
    for path in (f"/repos/dreams/{n}", f"/repos/dreams/{n}/contents/README.md", "/orgs/dreams"):
        with pytest.raises(urllib.error.HTTPError) as e:
            api(forgejo.url, "GET", path, agent_token)
        assert e.value.code == 404, path
    with pytest.raises(urllib.error.HTTPError) as e:
        api(forgejo.url, "POST", f"/repos/dreams/{n}/contents/x.md", agent_token,
            {"content": "eA==", "message": "x"})
    assert e.value.code in (403, 404)
    host = forgejo.url.removeprefix("http://")
    push = subprocess.run(
        ["sh", "-c", 'set -eu; cd "$(mktemp -d)"; git init -q -b main; echo x > x.md; git add x.md; '
                     'git -c user.name=a -c user.email=a@example.com commit -qm x; git push -q "$URL" main 2>&1'],
        capture_output=True, text=True,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "GIT_TERMINAL_PROMPT": "0",
             "URL": f"http://{agent_user}:{agent_token}@{host}/dreams/{n}.git"})
    assert push.returncode != 0 and ("not found" in push.stdout.lower() or "403" in push.stdout), push.stdout
    assert [f["name"] for f in api(forgejo.url, "GET", f"/repos/dreams/{n}/contents", forgejo.token)] == ["README.md"]
    # AgentHost writes a dream (2/6 does this): Repair copies it, from Forgejo's real archive.
    api(forgejo.url, "POST", f"/repos/dreams/{n}/contents/2026-12-31T041200Z/bedtime.md", token,
        {"content": base64.b64encode(b"a dream\n").decode(), "message": "a dream"})
    assert c.post(f"/agents/{n}/repair", headers=H).status_code == 200
    assert (copies / n / "2026-12-31T041200Z" / "bedtime.md").read_text() == "a dream\n"
    # Delete archives it, kept with its history; added again, it is AgentHost's to write again.
    assert c.delete(f"/agents/{n}", headers=H).status_code == 204
    assert api(forgejo.url, "GET", f"/repos/dreams/{n}", forgejo.token)["archived"] is True
    assert c.post("/agents", json={"name": n, "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    repo = api(forgejo.url, "GET", f"/repos/dreams/{n}", forgejo.token)
    assert repo["archived"] is False and repo["private"] is True
    assert {s["step"]: s["state"] for s in c.get(f"/agents/{n}", headers=H).json()["setup"]["steps"]}["dreams"] == "done"
    assert c.delete(f"/agents/{n}", headers=H).status_code == 204


def test_dream_is_recorded_as_one_commit(forgejo, agenthost, monkeypatch, tmp_path):
    """Bedtime's record (2/6) on a real Forgejo: <id>/bedtime.md in one commit, through the contents API for
    several files (3/6 adds the Dreamers' files to the same commit), then in the copy. A dream of the same
    name can't overwrite it."""
    from datetime import datetime, timezone
    c, n = agenthost, "it-sleeper"
    token = dreams_owner(forgejo)
    copies = tmp_path / "dreams"

    def dreams_copy(name, tarball):
        (copies / name).mkdir(parents=True, exist_ok=True)
        (tmp_path / "in.tar").write_bytes(tarball)
        subprocess.run(["sh", "-c", ah.DREAMS_SYNC_SCRIPT], check=True, env={
            "DREAMS": str(copies / name), "TARBALL": str(tmp_path / "in.tar"), "PATH": "/usr/bin:/bin"})
    monkeypatch.setattr(ah, "FORGEJO_DREAMS_TOKEN", token)
    monkeypatch.setattr(ah, "FORGEJO_DREAMS_ORG", "dreams")
    monkeypatch.setattr(ah, "dreams_copy", dreams_copy)
    assert c.post("/agents", json={"name": n, "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    before = api(forgejo.url, "GET", f"/repos/dreams/{n}/commits?limit=50", forgejo.token)
    d = {"id": "2026-12-31T041200Z", "from": datetime(2026, 12, 30, 4, 12, tzinfo=timezone.utc),
         "to": datetime(2026, 12, 31, 4, 12, tzinfo=timezone.utc), "stop": "it was idle", "sources": {},
         "dreamers": {}, "outputs": {}, "problems": []}
    md = ah.manifest(n, d)  # what bedtime_record commits (since 3/7 it is written there, with the Dreamers)
    ah.bedtime_record(n, d)
    assert d["recorded"] and d["problems"] == [] and ah.state[n]["dream"]["to"] == "2026-12-31T04:12:00Z"
    after = api(forgejo.url, "GET", f"/repos/dreams/{n}/commits?limit=50", forgejo.token)
    assert len(after) == len(before) + 1
    assert after[0]["commit"]["message"].strip() == ("Dream 2026-12-31T041200Z of it-sleeper: 2026-12-30T04:12:00Z "
                                                     "to 2026-12-31T04:12:00Z")
    got = api(forgejo.url, "GET", f"/repos/dreams/{n}/contents/2026-12-31T041200Z/bedtime.md", forgejo.token)
    assert base64.b64decode(got["content"]).decode() == md and "dream: 2026-12-31T041200Z" in md
    assert (copies / n / "2026-12-31T041200Z" / "bedtime.md").read_text() == md
    with pytest.raises(ValueError, match=r"recording it in dreams/it-sleeper: forgejo: 422"):
        ah.bedtime_record(n, {**d, "problems": []})
    assert c.delete(f"/agents/{n}", headers=H).status_code == 204


def test_snapshot_takes_the_agents_prs_with_its_own_token(forgejo, agenthost, tmp_path):
    """The snapshot's forgejo source (5/7) on a real Forgejo: with the agent's own token, the PR it opened, with
    its commit, a review and its comment, and the conversation; not a PR someone else opened; and the
    agent's token, which its PR's description holds, replaced."""
    from datetime import datetime, timedelta, timezone
    c, n = agenthost, "it-pr"
    assert c.post("/agents", json={"name": n, "cpus": 0.5, "memory_mb": 256}, headers=H).status_code == 201
    user, token = ah.state[n]["forgejo"]["user"], ah.state[n]["forgejo"]["token"]
    frm = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)

    def pull(who, owner, repo, title, body):
        api(forgejo.url, "POST", "/user/repos", who, {"name": repo, "auto_init": True, "private": True})
        api(forgejo.url, "POST", f"/repos/{owner}/{repo}/contents/notes.txt", who,
            {"content": base64.b64encode(b"hello\n").decode(), "message": f"{title}: add notes", "new_branch": "feature"})
        return api(forgejo.url, "POST", f"/repos/{owner}/{repo}/pulls", who,
                   {"title": title, "head": "feature", "base": "main", "body": body})
    mine = pull(token, user, "work", "Add notes", f"Pushed as {token}.")
    pull(forgejo.token, "root", "roots", "Root's own", "")
    api(forgejo.url, "POST", f"/repos/{user}/work/pulls/{mine['number']}/reviews", forgejo.token,
        {"body": "One thing", "event": "REQUEST_CHANGES",
         "comments": [{"path": "notes.txt", "body": "Say more", "new_position": 1}]})
    api(forgejo.url, "POST", f"/repos/{user}/work/issues/{mine['number']}/comments", forgejo.token, {"body": "Thanks"})
    calls = []
    real = ah.forgejo

    def recording(method, path, body=None, auth=None):
        calls.append((method, auth))
        return real(method, path, body, auth)
    with mock.patch.object(snapshot, "forgejo", recording):  # the snapshot's own reference to forge's forgejo()
        got = ah.snapshot_forgejo(n, {"from": frm, "to": frm + timedelta(minutes=10)}, tmp_path / "snap")
    assert got["pulls"] == 1 and got["commits"] == 1 and got["reviews"] == 1 and got["redacted"] == 1, got
    assert set(calls) == {("GET", f"token {token}")}  # read calls only, as the agent
    index = json.loads((tmp_path / "snap" / "forgejo" / "index.json").read_text())
    assert [x["pull"] for x in index["pulls"]] == [f"{user}/work#{mine['number']}"]
    pr = json.loads((tmp_path / "snap" / "forgejo" / user / "work" / f"{mine['number']}.json").read_text())
    assert pr["title"] == "Add notes" and pr["author"] == user and pr["body"] == "Pushed as [REDACTED]."
    assert pr["head"]["ref"] == "feature" and pr["base"]["ref"] == "main"
    assert [x["message"].strip() for x in pr["commits"]] == ["Add notes: add notes"]
    (review,) = pr["reviews"]
    assert review["reviewer"] == "root" and review["state"] == "REQUEST_CHANGES" and review["body"] == "One thing"
    assert [(x["path"], x["body"]) for x in review["comments"]] == [("notes.txt", "Say more")]
    assert [(x["author"], x["body"]) for x in pr["comments"]] == [("root", "Thanks")]
    assert c.delete(f"/agents/{n}", headers=H).status_code == 204
