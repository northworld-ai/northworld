# SPDX-License-Identifier: AGPL-3.0-only
"""Dreamers: the folders in AGENTHOST_DREAMERS_DIR, read and checked, and each run of one in AgentHost's own
containers."""
import hashlib
import io
import os
import re
import shlex
import tarfile
from pathlib import Path

import requests
import yaml
from docker.errors import DockerException, ImageNotFound

from agenthost.config import (
    DREAMERS_DIR, DREAMER_CPUS, DREAMER_MAX_TIMEOUT, DREAMER_MEMORY_MB, DREAMER_OUTPUT_MAX_KB, DREAMER_PIDS_LIMIT,
    DREAMER_TIMEOUT, ENV_DENY, ENV_NAME, LABEL, NETWORK, PREFIX, SECRET_NAME, WUJI_AGENT_URL,
)
from agenthost.dreams import now, utc
from agenthost.dreams.snapshot import size_text
from agenthost.fleet import dk, svname, volume_job
from agenthost.gateway import dreamer_token, dreamer_token_name, dreamer_tokens_sync
from agenthost.shared import rules
from agenthost.state import (
    credentials, dreamer_registry, dreamer_token_trouble, dreamer_tokens, dreamers_read, lock, log, redact, state,
)


# --- Dreamers: folders with a compose file, configured at run time ---------------------
# A Dreamer is a folder in DREAMERS_DIR, named like an agent, with a compose.yaml: its `x-dreamer` block
# (title, about, timeout, model) and its services, one of which is `dreamer`. Adding one needs no change
# here: add the folder, then Reload dreamers.
#
# AgentHost never hands a compose file to Docker, and never runs `docker compose`. It reads the file itself
# (parse_dreamer) and keeps only the small subset below; anything else is refused, naming the key, and that
# Dreamer can't be turned on. Every container a Dreamer gets is made in dreamer_container, from AgentHost's
# own template: the compose file chooses only the image, the command and literal environment values.
#
# Dreamers that use a model: `x-dreamer.model: true`. Such a Dreamer has a wuji token of its own (see
# dreamer_token and dreamer_tokens_sync), and its `dreamer` service, alone, gets it as WUJI_TOKEN with
# WUJI_URL, and joins the agents' network (AGENTHOST_NETWORK) as well as its run's, to reach wuji. Everything
# else is as for any Dreamer: the same template, limits and time limit, no write to the snapshot, and its
# helpers on the run's internal network only. Its calls are its own in MLflow (tagged `wuji.token =
# dreamer:<name>`), so the next snapshot, which takes the agent's calls only, holds none of them.
COMPOSE_KEYS = ("x-dreamer", "services")
X_DREAMER_KEYS = ("title", "about", "timeout", "model")
SERVICE_KEYS = ("image", "build", "command", "entrypoint", "working_dir", "environment")
BUILD_KEYS = ("context", "dockerfile")
DREAMER_NAME = rules.AGENT_NAME  # like an agent's (Spec.name)
DREAMER_RESERVED = ("bedtime",)  # <dream>/bedtime.md is the dream's own record
SERVICE_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,30}$")
IMAGE_REF = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,199}(:[A-Za-z0-9_][A-Za-z0-9._-]{0,127})?(@sha256:[0-9a-f]{64})?$")
DURATION = re.compile(r"^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$")
DREAM_ENV = ("DREAM_AGENT", "DREAM_FROM", "DREAM_TO")  # set by AgentHost on the `dreamer` service
COMPOSE_MAX_BYTES = 64 * 2**10
MAX_DREAMERS, MAX_SERVICES = 64, 8
# What a Dreamer's run can end in, per Dreamer, in bedtime.md and on the agent page.
DREAMER_OUTCOMES = ("ok", "nothing", "failed", "skipped")


class Invalid(ValueError):
    """A Dreamer that can't be used, and why."""


def compose_text(where: str, v) -> str:
    """A string from a compose file, as compose would read it: `$$` is a literal `$`. Interpolation
    (`${VAR}`, `$VAR`) is refused, since nothing of AgentHost's own environment may go in."""
    if not isinstance(v, str):
        raise Invalid(f"{where} must be text")
    if "$" in v.replace("$$", "") or "\0" in v:
        raise Invalid(f"{where}: variable interpolation (${{...}}) is not supported; write $$ for a literal $")
    return v.replace("$$", "$")


def compose_words(where: str, v) -> list[str]:
    """A command or entrypoint: a list of strings, or one string split like a shell would (as compose does)."""
    if isinstance(v, str):
        return shlex.split(compose_text(where, v))
    if not isinstance(v, list) or not v:
        raise Invalid(f"{where} must be a list of strings, or a string")
    return [compose_text(f"{where}[{i}]", x) for i, x in enumerate(v)]


def compose_env(where: str, v) -> dict[str, str]:
    """`environment`: a map of literal values. Names follow the agents' rules (ENV_NAME, ENV_DENY, and no
    SECRET_NAME: nothing in a compose file is secret), and AgentHost's DREAM_* are its own."""
    if not isinstance(v, dict):
        raise Invalid(f"{where} must be a map of NAME: value (the list form is not supported)")
    if len(v) > 64:
        raise Invalid(f"{where}: too many variables")
    out = {}
    for k, val in v.items():
        if not isinstance(k, str):  # YAML reads a bare ON, YES or NO as true/false
            raise Invalid(f"{where}: {k!r} is not a variable name (quote it)")
        if not ENV_NAME.fullmatch(k) or ENV_DENY.match(k):
            raise Invalid(f"{where}.{k}: variable not allowed")
        if k in DREAM_ENV:
            raise Invalid(f"{where}.{k}: set by AgentHost")
        if SECRET_NAME.search(k):
            raise Invalid(f"{where}.{k} looks like a credential: a Dreamer's compose file holds no secrets")
        if val is None:
            raise Invalid(f"{where}.{k} has no value: AgentHost passes nothing from its own environment")
        if isinstance(val, bool):
            val = "true" if val else "false"
        elif isinstance(val, (int, float)):
            val = str(val)
        out[k] = compose_text(f"{where}.{k}", val)
        if len(out[k]) > 8192:
            raise Invalid(f"{where}.{k}: value too long")
    return out


def duration(where: str, v) -> int:
    """x-dreamer.timeout: seconds (a number) or a compose duration (`10m`, `90s`, `1h30m`)."""
    if isinstance(v, bool) or not isinstance(v, (int, str)):
        raise Invalid(f"{where} must be a duration such as 10m")
    if isinstance(v, int):
        secs = v
    elif (m := DURATION.match(v.strip())) and any(m.groups()):
        h, mi, s = (int(x or 0) for x in m.groups())
        secs = h * 3600 + mi * 60 + s
    else:
        raise Invalid(f"{where}: {v!r} is not a duration such as 10m")
    if not 0 < secs <= DREAMER_MAX_TIMEOUT:
        raise Invalid(f"{where} must be more than 0 and at most {DREAMER_MAX_TIMEOUT // 60}m")
    return secs


def inside(folder: Path, rel, where: str, want_dir: bool) -> Path:
    """`rel`, a relative path from the compose file, as a path inside `folder` (symlinks resolved)."""
    rel = compose_text(where, rel)
    p = (folder / rel).resolve()
    if Path(rel).is_absolute() or not (p == folder.resolve() or folder.resolve() in p.parents):
        raise Invalid(f"{where}: {rel!r} is outside the Dreamer's folder")
    if not (p.is_dir() if want_dir else p.is_file()):
        raise Invalid(f"{where}: {rel!r} is not a {'folder' if want_dir else 'file'} in the Dreamer's folder")
    return p


def content_hash(context: Path, dockerfile: Path) -> str:
    """A digest of a build: every file in its context (path, bytes; a symlink by its target) and the
    Dockerfile's path. It tags the image, so a changed folder is built again."""
    h = hashlib.sha256(dockerfile.relative_to(context).as_posix().encode() + b"\0")
    for p in sorted(context.rglob("*")):
        rel = p.relative_to(context).as_posix().encode()
        if p.is_symlink():
            h.update(b"L" + rel + b"\0" + os.readlink(p).encode() + b"\0")
        elif p.is_file():
            h.update(b"F" + rel + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()[:16]


def parse_service(folder: Path, dreamer: str, svc: str, s) -> dict:
    where = f"services.{svc}"
    if not isinstance(s, dict):
        raise Invalid(f"{where} must be a map")
    if bad := [k for k in s if k not in SERVICE_KEYS]:
        raise Invalid(f"{', '.join(f'{where}.{k}' for k in map(str, bad))}: not allowed. A Dreamer's services may "
                      f"only have {', '.join(SERVICE_KEYS)}; AgentHost sets everything else")
    if ("image" in s) == ("build" in s):
        raise Invalid(f"{where} needs either image or build (one of them)")
    out = {"image": None, "build": None, "command": None, "entrypoint": None, "working_dir": None,
           "environment": compose_env(f"{where}.environment", s.get("environment") or {})}
    if "image" in s:
        ref = compose_text(f"{where}.image", s["image"])
        if not IMAGE_REF.match(ref):
            raise Invalid(f"{where}.image: {ref!r} is not an image reference")
        out["image"] = ref
    else:
        b = s["build"]
        b = {"context": b} if isinstance(b, str) else b
        if not isinstance(b, dict):
            raise Invalid(f"{where}.build must be a folder, or a map of context and dockerfile")
        if bad := [k for k in b if k not in BUILD_KEYS]:
            raise Invalid(f"{', '.join(f'{where}.build.{k}' for k in map(str, bad))}: not allowed. build may only "
                          "have context and dockerfile")
        context = inside(folder, b.get("context", "."), f"{where}.build.context", want_dir=True)
        dockerfile = inside(context, b.get("dockerfile", "Dockerfile"), f"{where}.build.dockerfile", want_dir=False)
        if folder.resolve() not in [dockerfile, *dockerfile.parents]:
            raise Invalid(f"{where}.build.dockerfile is outside the Dreamer's folder")
        image = f"{PREFIX}/dreamer-{dreamer}" + ("" if svc == "dreamer" else f"-{svc.replace('_', '-')}")
        out["build"] = {"context": str(context), "dockerfile": dockerfile.relative_to(context).as_posix(),
                        "tag": f"{image}:{content_hash(context, dockerfile)}"}
    for k in ("command", "entrypoint"):
        if s.get(k) is not None:
            out[k] = compose_words(f"{where}.{k}", s[k])
    if s.get("working_dir") is not None:
        wd = compose_text(f"{where}.working_dir", s["working_dir"])
        if not wd.startswith("/"):
            raise Invalid(f"{where}.working_dir must be an absolute path")
        out["working_dir"] = wd
    return out


def parse_dreamer(folder: Path) -> dict:
    """What the Dreamer in `folder` is, from its compose.yaml, keeping only what AgentHost allows (see
    above). Raises Invalid, saying which key or why, for anything else."""
    name = folder.name
    if not DREAMER_NAME.fullmatch(name):
        raise Invalid("the folder's name must be like an agent's: lowercase letters, digits and dashes")
    if name in DREAMER_RESERVED:
        raise Invalid(f"{name!r} is reserved: <dream>/{name}.md is the dream's own record")
    f = folder / "compose.yaml"
    if not f.is_file():
        raise Invalid("no compose.yaml in the folder")
    raw = f.read_bytes()
    if len(raw) > COMPOSE_MAX_BYTES:
        raise Invalid(f"compose.yaml is over {COMPOSE_MAX_BYTES // 2**10} KB")
    try:
        doc = yaml.safe_load(raw)
    except yaml.YAMLError as e:
        raise Invalid(f"compose.yaml is not valid YAML: {' '.join(str(e).split())[:300]}") from None
    if not isinstance(doc, dict):
        raise Invalid("compose.yaml must be a map with x-dreamer and services")
    if bad := [k for k in doc if k not in COMPOSE_KEYS]:
        raise Invalid(f"{', '.join(map(str, bad))}: not allowed. A Dreamer's compose.yaml may only have "
                      "x-dreamer and services; AgentHost makes its networks and volumes itself")
    x = doc.get("x-dreamer") or {}
    if not isinstance(x, dict):
        raise Invalid("x-dreamer must be a map")
    if bad := [k for k in x if k not in X_DREAMER_KEYS]:
        raise Invalid(f"{', '.join(f'x-dreamer.{k}' for k in map(str, bad))}: not allowed. x-dreamer may only "
                      f"have {', '.join(X_DREAMER_KEYS)}")
    if not isinstance(x.get("model", False), bool):
        raise Invalid("x-dreamer.model must be true or false")
    title = compose_text("x-dreamer.title", x.get("title", name))[:80]
    about = compose_text("x-dreamer.about", x.get("about", ""))[:500]
    services = doc.get("services")
    if not isinstance(services, dict) or "dreamer" not in services:
        raise Invalid("services must include `dreamer`, the service that gets /snapshot and /out")
    if len(services) > MAX_SERVICES:
        raise Invalid(f"at most {MAX_SERVICES} services")
    for svc in map(str, services):
        if not SERVICE_NAME.fullmatch(svc):
            raise Invalid(f"services.{svc}: a service's name is lowercase letters, digits, - and _")
    return {"name": name, "dir": str(folder), "title": title, "about": about, "model": bool(x.get("model")),
            "timeout": duration("x-dreamer.timeout", x.get("timeout", DREAMER_TIMEOUT)),
            "services": {str(svc): parse_service(folder, name, str(svc), s) for svc, s in services.items()},
            "error": None}


def load_dreamers() -> dict:
    """Read DREAMERS_DIR again, replacing the registry: one entry per folder (hidden ones are skipped),
    each either usable or with the reason it isn't."""
    found, error = {}, None
    try:
        folders = sorted(p for p in DREAMERS_DIR.iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError as e:
        folders, error = [], f"can't read {DREAMERS_DIR} (AGENTHOST_DREAMERS_DIR): {e.strerror or e}"
    if len(folders) > MAX_DREAMERS:
        error, folders = f"{len(folders)} folders in {DREAMERS_DIR}: only the first {MAX_DREAMERS} are read", \
            folders[:MAX_DREAMERS]
    for p in folders:
        try:
            found[p.name] = parse_dreamer(p)
        except (Invalid, OSError, RecursionError) as e:
            found[p.name] = {"name": p.name, "dir": str(p), "title": p.name, "error": str(e)}
    with lock:
        dreamer_registry.clear()
        dreamer_registry.update(found)
        dreamers_read.update(at=utc(now()), error=error)
    log.info("dreamers: %s", ", ".join(f"{k}{' (invalid)' if v['error'] else ' (model)' if v.get('model') else ''}"
                                      for k, v in found.items())
             or f"none in {DREAMERS_DIR}" + (f" ({error})" if error else ""))
    dreamer_tokens_sync()  # a model Dreamer gone from the folder has its token revoked
    return found


def duration_text(secs: int) -> str:
    h, m, s = secs // 3600, secs % 3600 // 60, secs % 60
    return "".join(f"{v}{u}" for v, u in ((h, "h"), (m, "m"), (s, "s")) if v) or "0s"


def dreamer_text(r: dict) -> str:
    """One Dreamer's outcome, as bedtime.md and the agent page show it: ok, nothing, failed: <why>,
    skipped: <why>."""
    return r["outcome"] + (f": {r['detail']}" if r.get("detail") else "")


def local_only(ref: str) -> bool:
    """Whether `ref` names an image that is only ever built on this machine, so it is never pulled: one tagged
    `:local` (the shipped Dreamers' northworld/dreamers:local), or one named as Northworld's compose file names
    what it builds (northworld/..., northworld-<service>). Pulled, such a name would come from Docker Hub, where
    Northworld owns no namespace: anyone could publish an image under it."""
    name, _, tag = ref.partition("@")[0].partition(":")  # IMAGE_REF: a `:` only ever starts the tag
    return tag == "local" or name.removeprefix("docker.io/").startswith(("northworld/", "northworld-"))


def dreamer_images(dr: dict) -> dict[str, str]:
    """Each service's image: built from the Dreamer's folder through the Docker API (tagged
    <prefix>/dreamer-<name>:<content hash>, so a changed folder is built again), or pulled when missing,
    unless it is local_only: then a missing one fails the Dreamer, and nothing is pulled."""
    out = {}
    for svc, s in dr["services"].items():
        if s["image"]:
            try:
                out[svc] = dk.images.get(s["image"]).id
            except ImageNotFound:
                if local_only(s["image"]):
                    raise Invalid(f"its image {s['image']} isn't built, and AgentHost never pulls an image that "
                                  "is built here: run `just update`") from None
                log.info("dreamer %s: pulling %s", dr["name"], s["image"])
                out[svc] = dk.images.pull(s["image"]).id
            continue
        b = s["build"]
        context = Path(b["context"])
        if content_hash(context, context / b["dockerfile"]) != b["tag"].rpartition(":")[2]:
            raise ValueError("its folder changed since the dreamers were read: press Reload dreamers")
        try:
            out[svc] = dk.images.get(b["tag"]).id
        except ImageNotFound:
            log.info("dreamer %s: building %s", dr["name"], b["tag"])
            out[svc] = dk.images.build(path=b["context"], dockerfile=b["dockerfile"], tag=b["tag"], rm=True,
                                       forcerm=True, labels={LABEL: "true", f"{PREFIX}.dreamer": dr["name"]})[0].id
    return out


def dreamer_container(n: str, d: dict, dr: dict, svc: str, image: str, run_name: str, out: str,
                      token: str | None = None):
    """The only place a Dreamer's containers are made, all from this one template, whatever its compose file
    says: uid 1000, no capabilities, no new privileges, a read-only root filesystem (a small /tmp in
    memory), CPU, memory and PID limits, no restart, on the run's own internal network (reached by its
    service name), and no credential of any kind. Only `dreamer` gets mounts: the snapshot read-only at
    /snapshot and an empty /out, both volumes; no host path is ever mounted. A model Dreamer's `dreamer`
    alone also gets its own wuji `token` and WUJI_URL (dreamer_run joins it to the agents' network)."""
    s = dr["services"][svc]
    env = dict(s["environment"])
    volumes = {}
    if svc == "dreamer":
        env |= {"DREAM_AGENT": n, "DREAM_FROM": utc(d["from"]), "DREAM_TO": utc(d["to"])}
        volumes = {svname(n): {"bind": "/snapshot", "mode": "ro"}, out: {"bind": "/out", "mode": "rw"}}
        if dr.get("model"):
            env |= {"WUJI_URL": WUJI_AGENT_URL, "WUJI_TOKEN": token}
    mem = f"{DREAMER_MEMORY_MB}m"
    return dk.containers.create(
        image, name=f"{run_name}_{svc}", hostname=svc, command=s["command"], entrypoint=s["entrypoint"],
        working_dir=s["working_dir"], environment=env,
        labels={LABEL: "true", f"{PREFIX}.name": n, f"{PREFIX}.job": "dreamer", f"{PREFIX}.dreamer": dr["name"]},
        user="1000:1000", privileged=False, cap_drop=["ALL"], security_opt=["no-new-privileges"],
        read_only=True, tmpfs={"/tmp": "size=64m,mode=1777"}, volumes=volumes,
        network=run_name, networking_config={run_name: dk.api.create_endpoint_config(aliases=[svc])},
        nano_cpus=int(DREAMER_CPUS * 1e9), mem_limit=mem, memswap_limit=mem, pids_limit=DREAMER_PIDS_LIMIT,
        restart_policy={"Name": "no"})


OUT_SCRIPT = 'set -eu; chmod 0777 "$OUT"'  # /out starts empty, and the Dreamer (uid 1000) may write it


def read_out(c) -> bytes:
    """/out of the `dreamer` container, after it exited, as a tar (Docker's archive of it), read no further
    than a little past what one allowed output file needs."""
    cap = DREAMER_OUTPUT_MAX_KB * 2**10 + 64 * 2**10
    stream, _ = c.get_archive("/out")
    data = bytearray()
    for chunk in stream:
        data += chunk
        if len(data) > cap:
            raise Invalid(f"it wrote more than {DREAMER_OUTPUT_MAX_KB} KB (AGENTHOST_DREAMER_OUTPUT_MAX_KB)")
    return bytes(data)


def dreamer_run(n: str, d: dict, dr: dict, images: dict[str, str],
                token: str | None = None) -> tuple[int | None, bytes]:
    """Run one Dreamer on the agent's snapshot: its own internal network (its services reach each other and
    nothing else), an empty /out volume, every service from dreamer_container, the helpers first. A model
    Dreamer's `dreamer` (only it, never a helper) also joins the agents' network, to reach wuji with its
    `token`. Waits for `dreamer` to exit, for at most its time limit, then removes everything. Returns its
    exit code (None: it was stopped at the time limit) and, on exit 0, /out as a tar."""
    run_name = f"{PREFIX}-{n}_dreamer_{dr['name']}"  # `_`: no agent's container, volume or network has one
    labels = {LABEL: "true", f"{PREFIX}.name": n, f"{PREFIX}.job": "dreamer", f"{PREFIX}.dreamer": dr["name"]}
    out = f"{run_name}_out"
    made = []
    if dr.get("model") and not token:
        raise ValueError("it uses a model, and has no wuji token")
    try:
        dreamer_cleanup(n, dr["name"])  # what a run cut short (AgentHost stopping) left behind
        dk.networks.create(run_name, driver="bridge", internal=True, labels=labels)
        try:  # makes the /out volume, empty, and lets uid 1000 write it
            volume_job(n, "dreamer-out", out, "/out", OUT_SCRIPT, {"OUT": "/out"}, None, 0, labels=labels)
        except ValueError as e:
            raise ValueError(f"preparing its /out: {e}") from None
        order = [svc for svc in dr["services"] if svc != "dreamer"] + ["dreamer"]
        for svc in order:
            made.append(dreamer_container(n, d, dr, svc, images[svc], run_name, out, token))
        if dr.get("model"):  # made[-1] is `dreamer`; its helpers stay on the run's internal network alone
            dk.networks.get(NETWORK).connect(made[-1])
        for c in made:
            c.start()
        main = made[-1]
        try:
            code = main.wait(timeout=dr["timeout"]).get("StatusCode")
        except requests.exceptions.RequestException:  # Docker's wait outlived the time limit
            try:
                main.kill()
            except DockerException:
                pass
            code = None
        try:
            tail = main.logs(tail=20).decode(errors="replace").strip()
            if tail:
                log.info("dreamer %s for %s (exit %s): %s", dr["name"], n, code, redact(tail, state[n])[-2000:])
        except DockerException:
            pass
        return code, (read_out(main) if code == 0 else b"")
    finally:
        for c in made:
            try:
                c.remove(force=True)
            except DockerException:
                pass
        dreamer_cleanup(n, dr["name"])


def dreamer_cleanup(n: str, name: str | None = None):
    """Remove the containers, network and /out volume of agent `n`'s Dreamer runs (of Dreamer `name`, or all)."""
    flt = {"label": [f"{PREFIX}.job=dreamer", f"{PREFIX}.name={n}", *([f"{PREFIX}.dreamer={name}"] if name else [])]}
    for listing, remove in ((lambda: dk.containers.list(all=True, filters=flt), lambda c: c.remove(force=True)),
                            (lambda: dk.networks.list(filters=flt), lambda x: x.remove()),
                            (lambda: dk.volumes.list(filters=flt), lambda v: v.remove(force=True))):
        try:
            found = listing()
        except DockerException:
            continue
        for x in found:
            try:
                remove(x)
            except DockerException:
                pass


CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def dreamer_output(n: str, tar: bytes, own: str | None = None) -> bytes | None:
    """Check what a Dreamer left in /out: nothing (None), or exactly one file, /out/dream.md, that is UTF-8
    text, at most DREAMER_OUTPUT_MAX_KB, and holds none of the credentials AgentHost holds for this agent,
    nor `own`, a model Dreamer's own wuji token, nor any other Dreamer's (an exact match: AgentHost issued
    them all). Raises Invalid, saying why, for anything else."""
    with tarfile.open(fileobj=io.BytesIO(tar), mode="r:") as t:
        members = [m for m in t.getmembers() if m.name.strip("/") not in ("out", ".", "")]
        if not members:
            return None
        names = sorted(m.name.strip("/").removeprefix("out/") for m in members)
        if len(members) != 1 or not members[0].isfile() or names != ["dream.md"]:
            shown = ", ".join(CONTROL.sub("?", x)[:60] for x in names[:5]) + (" …" if len(names) > 5 else "")
            raise Invalid(f"it wrote {shown}: a Dreamer writes exactly one file, /out/dream.md")
        if members[0].size > DREAMER_OUTPUT_MAX_KB * 2**10:
            raise Invalid(f"/out/dream.md is {size_text(members[0].size)}, over {DREAMER_OUTPUT_MAX_KB} KB "
                          "(AGENTHOST_DREAMER_OUTPUT_MAX_KB)")
        data = t.extractfile(members[0]).read()
    if not data:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Invalid("/out/dream.md is not valid UTF-8 text") from None
    if CONTROL.search(text):
        raise Invalid("/out/dream.md is not text: it has control characters")
    if what := credential_in(n, text, own):
        raise Invalid(f"/out/dream.md holds {what}")
    return data


def credential_in(n: str, text: str, own: str | None = None) -> str | None:
    """The exact-match credential scan, for the Dreamers' outputs and every snapshot source: what `text`
    holds, if it holds `own` (a model Dreamer's own wuji token) or any credential AgentHost holds for agent
    `n` (credentials(), the model Dreamers' tokens among them). AgentHost issued them all, so it looks for
    them exactly, not for patterns."""
    if own and own in text:
        return "the Dreamer's own wuji token"
    if any(v in text for v in credentials(state[n])):
        return "a credential AgentHost holds for this agent"
    return None


def dream_with(n: str, d: dict, dr: dict) -> dict:
    """One Dreamer's run for this dream, and its outcome: ok (its output is kept in d["outputs"], to be
    committed), nothing, or failed. Never raises."""
    token = None
    if dr.get("model"):
        try:
            with lock:  # issued when it was turned on; if wuji couldn't then (or it was revoked since), now
                token = dreamer_token(dr["name"])["token"]
        except (ValueError, KeyError, TypeError) as e:
            with lock:
                dreamer_token_trouble[dr["name"]] = f"its wuji token could not be issued: {e}"
            return {"outcome": "failed",
                    "detail": redact(f"it uses a model, and its wuji token could not be issued: {e}", state[n])[:500]}
    try:
        code, tar = dreamer_run(n, d, dr, dreamer_images(dr), token)
        if code is None:
            return {"outcome": "failed", "detail": f"stopped at its time limit ({duration_text(dr['timeout'])})"}
        if code != 0:
            return {"outcome": "failed", "detail": f"it exited with {code}"}
        data = dreamer_output(n, tar, token)
    except Invalid as e:
        return {"outcome": "failed", "detail": str(e)}
    except (DockerException, OSError, ValueError, KeyError, TypeError, tarfile.TarError) as e:
        return {"outcome": "failed", "detail": redact(f"{getattr(e, 'explanation', None) or e}", state[n])[:500]}
    if data is None:
        return {"outcome": "nothing"}
    d["outputs"][dr["name"]] = data
    return {"outcome": "ok", "file": f"{dr['name']}.md"}


def dreamers_of(n: str) -> list[dict]:
    """The agent's Dreamers: every Dreamer in the registry, and any turned on for it that is gone from it,
    each with whether it is on, and `state` ok, invalid (with `error`) or missing."""
    on = set(state[n].get("dreamers") or [])
    with lock:
        reg = dict(dreamer_registry)
    out = [{"name": k, "title": v.get("title") or k, "on": k in on, "state": "invalid" if v.get("error") else "ok",
            **({"error": v["error"]} if v.get("error") else {}), **({"model": True} if v.get("model") else {})}
           for k, v in sorted(reg.items())]
    return out + [{"name": k, "title": k, "on": True, "state": "missing"} for k in sorted(on - set(reg))]


def dreamers_view() -> dict:
    with lock:
        reg = [dict(v) for _, v in sorted(dreamer_registry.items())]
        read = dict(dreamers_read)
        tokens = {k: {"name": t["name"], "issued": bool(t.get("token"))} for k, t in dreamer_tokens.items()}
        trouble = dict(dreamer_token_trouble)
    return {"dir": str(DREAMERS_DIR), "read": read["at"], "error": read["error"],
            "dreamers": [{"name": v["name"], "title": v.get("title"), "about": v.get("about"),
                          "timeout": v.get("timeout"), "model": v.get("model"), "error": v.get("error"),
                          # a model Dreamer's own wuji token: its name and whether it is issued, never its value
                          "token": ({"name": dreamer_token_name(v["name"]), "issued": False} | tokens.get(v["name"], {})
                                    | ({"trouble": trouble[v["name"]]} if v["name"] in trouble else {}))
                                   if v.get("model") or v["name"] in tokens else None,
                          "services": {svc: {"image": s["image"] or s["build"]["tag"], "built": bool(s["build"])}
                                       for svc, s in (v.get("services") or {}).items()},
                          "on_for": sorted(n for n, a in state.items() if v["name"] in (a.get("dreamers") or []))}
                         for v in reg],
            # tokens of Dreamers gone from the folder that could not be revoked yet (retried on Reload)
            "unrevoked": [{"dreamer": k, "name": t["name"], "trouble": trouble.get(k)}
                          for k, t in sorted(tokens.items()) if k not in {v["name"] for v in reg}]}
