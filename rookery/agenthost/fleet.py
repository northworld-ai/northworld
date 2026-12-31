# SPDX-License-Identifier: AGPL-3.0-only
"""Docker: the names of an agent's container and volumes, the agent image, run() (the only place an agent's container
is made), the one-shot containers, and the fleet's limits."""
import hashlib
import json
import socket
import tarfile
import tempfile

import docker
from docker.errors import DockerException, ImageNotFound, NotFound
from fastapi import HTTPException

from agenthost.config import (
    CAP_DROP, E, FORGEJO_SSH_PORT, FORGEJO_URL, HEARTBEAT_STACK, IMAGE, IMAGES_DIR, LABEL, MAX_AGENTS, MAX_CPUS,
    MAX_MEMORY_MB, MULTICA_SERVER_URL, NETWORK, PIDS_LIMIT, PREFIX, TOTAL_CPUS, TOTAL_MEMORY_MB,
)
from agenthost.gateway import wuji_env
from agenthost.state import Spec, log, state


dk = docker.from_env()


def my_stack() -> str | None:
    """The compose project this AgentHost runs in: AGENTHOST_HEARTBEAT_STACK, else the one its own container is in
    (found by its hostname, Docker's default for which is the short container ID). None when there is none."""
    if HEARTBEAT_STACK:
        return HEARTBEAT_STACK
    me = socket.gethostname()
    return next((c.labels.get("com.docker.compose.project") for c in dk.containers.list()
                 if c.id.startswith(me) or c.name == me), None)


def container_env(n: str) -> dict:
    """Everything an agent's container gets. AgentHost's own variables come last and win."""
    a = state[n]
    spec, fj, mc = a["spec"], a.get("forgejo"), a.get("multica")
    env = {**spec["env"], **a["secrets"], "AGENTHOST_NAME": n}
    # Credentials only go with the address the operator set: without MULTICA_SERVER_URL the
    # multica CLI would log in to its built-in default server.
    if mc and MULTICA_SERVER_URL:  # the agent's own runtime account's token; AgentHost's MULTICA_TOKEN never enters
        env |= {"MULTICA_SERVER_URL": MULTICA_SERVER_URL, "MULTICA_TOKEN": mc["token"]}
    if fj and FORGEJO_URL:
        env |= {"FORGEJO_URL": FORGEJO_URL, "FORGEJO_SSH_PORT": FORGEJO_SSH_PORT, "FORGEJO_USER": fj["user"],
                "FORGEJO_TOKEN": fj["token"], "GIT_EMAIL": fj["email"]}
    return env | wuji_env(n, a)


# --- Docker ------------------------------------------------------------------
def cname(n): return f"{PREFIX}-{n}"
def vname(n): return f"{PREFIX}-{n}-home"
def dvname(n): return f"{PREFIX}-{n}-dreams"
def svname(n): return f"{PREFIX}-{n}-snapshot"  # a dream's snapshot, only while the dream runs


def container(n):
    try:
        c = dk.containers.get(cname(n))
    except NotFound:
        return None
    if c.labels.get(LABEL) != "true":
        raise HTTPException(409, "name collides with a container AgentHost does not manage")
    return c


def images_digest() -> str:
    """A digest of images/ (Dockerfile, entrypoint.sh), kept as a label on the image built from it."""
    h = hashlib.sha256()
    for p in sorted(IMAGES_DIR.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(IMAGES_DIR).as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()[:16]


def build(fresh=False):
    """The agent image. Built when missing, or when images/ changed since it was built (so a new
    entrypoint.sh reaches agents with the AgentHost that ships it: only the layers after the change
    are rebuilt). `fresh` rebuilds everything from upstream."""
    digest = images_digest()
    if not fresh:
        try:
            img = dk.images.get(IMAGE)
            if img.labels.get(f"{PREFIX}.images") == digest:
                return img
            log.info("%s was built from an older %s: rebuilding", IMAGE, IMAGES_DIR)
        except ImageNotFound:
            pass
    log.info("building %s", IMAGE)
    return dk.images.build(path=str(IMAGES_DIR), tag=IMAGE, labels={LABEL: "true", f"{PREFIX}.images": digest},
                           pull=fresh, nocache=fresh, rm=True)[0]


# Docker restarts an agent that crashes, and when the Docker daemon starts, unless it was stopped
# (`docker stop`: by Stop here, or by the stack it serves stopping its agents). "always" would bring a
# stopped agent back at the next reboot.
RESTART_POLICY = {"Name": "unless-stopped"}


def stale_network(c) -> bool:
    """`c` is attached to an agents' network that has since been removed and made again (`docker compose
    down` removes it once no agent runs on it): Docker can't start it on the old one any more."""
    nid = ((c.attrs.get("NetworkSettings") or {}).get("Networks") or {}).get(NETWORK, {}).get("NetworkID")
    return bool(nid) and nid != dk.networks.get(NETWORK).id


def run(n: str, start: bool = True):
    """Start agent `n`, or with `start` False (it is stopped here) only make sure it has a container. The
    only place containers are created.

    The container is recreated only when its config (env, limits) or the image changed, or its network
    was made again, so anything an agent installed on the root filesystem survives stop/start and
    service restarts. The home volume lives as long as the agent. With `start` False an existing
    container is left as it is, stopped, and a missing one is created but not started.
    """
    old = container(n)
    if old and old.attrs["HostConfig"]["RestartPolicy"].get("Name") != RESTART_POLICY["Name"]:
        old.update(restart_policy=RESTART_POLICY)  # made by an older AgentHost, with "always"
    if old and not start:
        return
    spec = state[n]["spec"]
    env = container_env(n)
    img = build()
    mem = f"{spec['memory_mb']}m"
    # The only mounts: its home, and the copy of its dreams repository, read-only (see dreams_step).
    volumes = {vname(n): {"bind": "/home/node", "mode": "rw"}, dvname(n): {"bind": "/dreams", "mode": "ro"}}
    config = hashlib.sha256(json.dumps([env, img.id, mem, spec["cpus"], PIDS_LIMIT, NETWORK, CAP_DROP, volumes],
                                       sort_keys=True).encode()).hexdigest()[:16]
    if old:
        if old.labels.get(f"{PREFIX}.config") == config and not stale_network(old):
            if old.status == "restarting":  # crash-looping: try again now, not after Docker's backoff
                old.restart(timeout=10)
            elif old.status != "running":
                old.start()
            return
        old.remove(force=True)
    for v in volumes:
        dk.volumes.create(v, labels={LABEL: "true"})
    c = dk.containers.create(
        IMAGE, name=cname(n), hostname=n,
        labels={LABEL: "true", f"{PREFIX}.name": n, f"{PREFIX}.config": config}, environment=env,
        user="1000:1000", privileged=False, cap_drop=CAP_DROP,
        volumes=volumes,
        network=NETWORK,
        nano_cpus=int(spec["cpus"] * 1e9), mem_limit=mem, memswap_limit=mem, pids_limit=PIDS_LIMIT,
        restart_policy=RESTART_POLICY,
    )
    if start:
        c.start()


def volume_job(n: str, job: str, volume: str, mount: str, script: str, env: dict, tarball, size: int,
               labels: dict | None = None):
    """Run `script` on `volume` (at `mount`) in a one-shot container of the agent image: root with no
    capabilities, no network, only that volume mounted, and `tarball` (a file of `size` bytes, or None
    for none) put in at /tmp/<job>.tar before it starts; nothing else goes in. Raises ValueError when the
    script fails. `labels` go on the volume, when this makes it."""
    img = build()
    dk.volumes.create(volume, labels=labels or {LABEL: "true"})
    c = dk.containers.create(
        img.id, entrypoint=["sh", "-c", script], user="0:0", environment=env,
        labels={LABEL: "true", f"{PREFIX}.name": n, f"{PREFIX}.job": job},
        volumes={volume: {"bind": mount, "mode": "rw"}}, network_disabled=True,
        cap_drop=["ALL"], mem_limit="256m", pids_limit=64)
    try:
        if tarball is not None:
            with tempfile.TemporaryFile() as outer:
                with tarfile.open(fileobj=outer, mode="w") as t:
                    info = tarfile.TarInfo(f"{job}.tar")
                    info.size, info.mode = size, 0o600
                    t.addfile(info, tarball)
                outer.seek(0)
                c.put_archive("/tmp", outer)  # streamed from the file
        c.start()
        code = c.wait(timeout=300).get("StatusCode")
        if code != 0:
            raise ValueError(f"copying it to {volume} failed (exit {code}): "
                             f"{c.logs(tail=20).decode(errors='replace').strip()}")
    finally:
        c.remove(force=True)


def usage(c) -> dict | None:
    try:
        s = c.stats(stream=False)
        cpu = s["cpu_stats"]["cpu_usage"]["total_usage"] - s["precpu_stats"]["cpu_usage"]["total_usage"]
        system = s["cpu_stats"]["system_cpu_usage"] - s["precpu_stats"]["system_cpu_usage"]
        ncpu = s["cpu_stats"].get("online_cpus", 1)
        return {"cpu_percent": round(cpu / system * ncpu * 100, 1) if system > 0 else 0.0,
                "memory_mb": round(s["memory_stats"]["usage"] / 2**20, 1)}
    except (KeyError, TypeError, DockerException):
        return None


def check_capacity(spec: Spec):
    if spec.cpus > MAX_CPUS or spec.memory_mb > MAX_MEMORY_MB:
        raise HTTPException(422, f"per-agent limit is {MAX_CPUS} cpus / {MAX_MEMORY_MB} MB")
    if len(state) >= MAX_AGENTS:
        raise HTTPException(409, f"agent limit ({MAX_AGENTS}) reached")
    cpus = sum(a["spec"]["cpus"] for a in state.values()) + spec.cpus
    mem = sum(a["spec"]["memory_mb"] for a in state.values()) + spec.memory_mb
    if cpus > TOTAL_CPUS or mem > TOTAL_MEMORY_MB:
        raise HTTPException(409, f"host capacity ({TOTAL_CPUS:g} cpus / {TOTAL_MEMORY_MB} MB, {limits_source()}) "
                                 f"would be exceeded: all agents would reserve {cpus:g} cpus / {mem} MB")


def limits_source() -> str:
    """Where the host-wide totals came from, so a missing .env entry is visible."""
    unset = [k for k in ("AGENTHOST_TOTAL_CPUS", "AGENTHOST_TOTAL_MEMORY_MB") if k not in E]
    return f"default: {' and '.join(unset)} not set" if unset else "from AGENTHOST_TOTAL_CPUS/AGENTHOST_TOTAL_MEMORY_MB"
