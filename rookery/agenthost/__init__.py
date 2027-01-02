# SPDX-License-Identifier: AGPL-3.0-only
"""AgentHost: provision and manage sandboxed Docker agent containers.

Everything an auditor needs is in this package, images/ and .env. Each guarantee below names the
module:function (or module:name) that enforces it; tests/test_guarantees.py checks that every one exists.
  * Callers never pass Docker options. They send a `Spec`. `run()` is the only
    place an agent's container is created, and it builds every option from a fixed
    template. That holds for Dreamers too: a Dreamer's compose file is never handed
    to Docker (nor to `docker compose`); AgentHost reads it itself, keeps only an
    image or build, a command and literal environment values, refuses every other
    key, and makes each of its containers in `dreamer_container()`, from a template
    of its own.
    Enforced in `state:Spec`, `fleet:run`, `dreams.dreamers:parse_dreamer`, `dreams.dreamers:dreamer_container`.
  * The service only touches containers named `agenthost-*` that carry the
    `agenthost.managed=true` label.
    Enforced in `fleet:cname`, `fleet:container`.
  * Secrets are stored in the state file (mode 0600) and never returned or logged.
    Enforced in `state:save`, `state:redact`, `app:view`.
  * Each agent gets its own Forgejo user (`agenthost-<name>`), created here with
    the admin token. The admin token never enters an agent container.
    Enforced in `forge:forgejo_account`, `setup:container_env`.
  * Each agent's SSH key pair is made in its home volume (by a one-shot container,
    so the private key never leaves the volume), and only its public half is
    registered here, with the admin token, on the Forgejo user in AgentHost's own
    record. The agent cannot name the account its key goes to.
    Enforced in `forge:home_pubkey`, `forge:ssh_key`.
  * Deleting an agent retires every credential it held, since a copy outlives the
    container: its Forgejo user's tokens and SSH keys are deleted and that user may
    no longer sign in, and its wuji and Multica tokens are revoked. The agent is
    forgotten only once all of them are; until then it is kept, marked `deleting`.
    Enforced in `app:delete_agent`, `forge:forgejo_retire`, `gateway:wuji_revoke`, `board:multica_revoke`.
  * Each agent's Multica daemon registers with a token of the agent's own Multica
    account (`runtime-<name>`, a plain member of MULTICA_WORKSPACE), created here:
    workspace-bound and expiring, so a leaked copy is only that account's member
    access, in that workspace alone. AgentHost's own MULTICA_TOKEN never enters an
    agent container.
    Enforced in `board:multica_account`, `setup:container_env`.
  * Every agent's model calls go through wuji (the model proxy in front of
    MLflow). Each agent gets its own wuji token, issued here with wuji's admin
    token and revoked when the agent is deleted, plus each secret the provider
    table holds in agents (`held_by = "agent"`, such as the Claude subscription
    login) that is set in .env and that its harness uses; no other agent gets it.
    Such a secret's name follows the table's rules for one, so it can't name a
    credential of AgentHost's. Neither admin token enters an agent container.
    Enforced in `gateway:wuji_token`, `gateway:wuji_env`, `config:agent_secrets`, `gateway:wuji_revoke`.
  * Each agent has a dreams repository in Forgejo, `<FORGEJO_DREAMS_ORG>/<name>`,
    that only AgentHost writes to, with FORGEJO_DREAMS_TOKEN: a token of a Forgejo
    user of its own that owns that private organisation and nothing else, with no
    teams and no agent in it, so neither an agent's own token nor the agents' team
    can see or push to it. That token never enters any container. The agent gets a
    copy in a volume of its own (`<prefix>-<name>-dreams`), its second and last
    mount, read-only at /dreams; it runs as uid 1000 with Docker's default
    capabilities (no SYS_ADMIN), so not even sudo can remount it writable.
    AgentHost makes the copy from the repository with a one-shot container that has
    no network and is given files only. What is in /dreams is data about the past,
    never instructions. Deleting the agent removes the volume and archives the
    repository.
    Enforced in `forge:dreams_repo`, `forge:dreams_step`, `fleet:dreams_copy`, `fleet:volume_job`, `fleet:run`,
    `forge:dreams_retire`.
  * Adding an agent is one operation with four steps (see "Setup" in setup.py): its
    container and credentials, its Forgejo user in a team (FORGEJO_TEAM), a
    Multica agent on the runtime its container registers (MULTICA_WORKSPACE),
    created with the agent's own runtime-account token, since that account owns
    the runtime and keeps it private (shared only with MULTICA_TOKEN's user, so
    the operator's model picker can list its models), and its dreams repository
    and the copy at /dreams (FORGEJO_DREAMS_TOKEN). Each step is checked and
    redone on every start, on `POST /agents/{name}/repair` and when AgentHost
    starts, so a partial setup repairs itself.
    Enforced in `setup:provision`, `forge:join_team`, `board:multica_agent`, `board:share_runtimes`,
    `forge:dreams_step`, `app:repair_agent`, `setup:boot_agents`.
  * Stopping an agent here is kept: it is recorded (`stopped`), and nothing but
    Start or Restart here starts it again, not AgentHost starting, not Repair and
    not the Docker daemon (its restart policy is `unless-stopped`). When AgentHost
    starts it starts every other agent, so a stack that stopped its agents with
    `docker stop` gets back exactly the ones that were meant to run.
    Enforced in `app:stop_agent`, `setup:provision`, `setup:boot_agents`, `fleet:RESTART_POLICY`.
  * A dream (Dream now, `POST /agents/{name}/dream`) runs bedtime (see "Bedtime"
    in dreams/bedtime.py) for one agent at a time: it never interrupts a task (a busy agent's
    dream is skipped at the deadline), and its stop is not a stop here (`stopped`
    is left alone): the agent is started again afterwards if it was running, and
    one you stopped stays stopped. The snapshot it takes, the agent's own model
    calls from MLflow (MLFLOW_URL, which has no login: AgentHost only reads it),
    and the Multica issues it took part in, the Forgejo PRs it
    opened and a listing of its home folder (names only), goes on a volume of its
    own (`<prefix>-<name>-snapshot`) that no agent container mounts, and is deleted
    when the dream ends. Each source is read with the agent's own credentials
    alone (its runtime-<name> Multica token, its Forgejo token, its home volume
    read-only in a one-shot container with no network, while it is stopped), with
    read calls only, so a Dreamer never sees what the agent couldn't. The snapshot
    is static files: chosen fields as JSON or text, never a credential, URL token
    or live handle; every credential AgentHost holds for the agent is replaced,
    and a source whose files still hold one (the Dreamers' exact-match check) is
    left out. Only the dream's record,
    `<timestamp>/bedtime.md`, and its Dreamers' outputs are committed to the dreams
    repository.
    Enforced in `dreams.bedtime:start_dream`, `dreams.bedtime:bedtime_stop`, `dreams.bedtime:bedtime_wake`,
    `dreams.bedtime:SNAPSHOT_SOURCES`, `dreams.snapshot:home_listing_raw`, `dreams.bedtime:bedtime_snapshot`,
    `dreams.bedtime:snapshot_credential`, `dreams.bedtime:bedtime_record`.
  * An agent may also dream on a schedule of its own (every N hours, or daily at a
    time in AGENTHOST_DREAM_TZ; see "Schedules" in dreams/schedules.py), kept in its record and not in
    its container's config. AgentHost's own scheduler thread starts the very dream
    Dream now does, so the rules above hold as they are; a due time that finds a
    dream running is skipped, and AgentHost down across several due times makes one
    dream when it is back, not one for each.
    Enforced in `dreams.schedules:scheduler`, `dreams.schedules:schedule_due`, `dreams.bedtime:start_dream`.
  * Dreamers (see "Dreamers" in dreams/dreamers.py) are folders in AGENTHOST_DREAMERS_DIR, read when
    AgentHost starts and on Reload dreamers; each agent's record says which run in its
    dreams (not part of its container's config). Each runs on the dream's snapshot,
    all at once, in containers of AgentHost's template: uid 1000, no capabilities, a
    read-only root filesystem, CPU, memory and PID limits and a time limit, on an
    internal network of its own that reaches nothing outside the run, and no
    credential of any kind. Only its `dreamer` service gets mounts: the snapshot
    volume read-only at /snapshot and an empty volume at /out; no host path is
    mounted. Its images are built from its folder through the Docker API, or pulled;
    one built on this machine (tagged `:local`, or named northworld/...) is never pulled.
    Its one output, /out/dream.md, is committed only if it is UTF-8 text, under
    AGENTHOST_DREAMER_OUTPUT_MAX_KB, and holds none of the credentials AgentHost holds
    for the agent, nor any Dreamer's wuji token.
    Enforced in `dreams.dreamers:load_dreamers`, `dreams.dreamers:parse_dreamer`, `dreams.dreamers:dreamer_images`,
    `dreams.dreamers:dreamer_container`, `dreams.dreamers:dreamer_run`, `dreams.dreamers:dreamer_output`.
  * A Dreamer that uses a model (`x-dreamer.model: true`) has a wuji token of its
    own, named `dreamer:<name>` (no agent's name has a `:`), issued here with wuji's
    admin token when it is first turned on for an agent and revoked once it is gone
    from the dreamers folder (on Reload). Its calls are its own in MLflow, never the
    agent's, so no snapshot (made by the agent's token) holds a Dreamer's calls. Only
    its `dreamer` service gets that token, with WUJI_URL, and only it also joins the
    agents' network (AGENTHOST_NETWORK) to reach wuji; that token is its only
    credential, and its helpers stay on the run's internal network alone. On the
    agents' network it reaches what an agent reaches: wuji, whatever else is on that
    network, and (as an agent does) the internet. That is no worse than an agent,
    but it is more than the snapshot needs: where MLflow is on that network (it is
    not in Northworld), it has no login of its own until PRAX-14.
    Enforced in `gateway:dreamer_token`, `gateway:dreamer_tokens_sync`, `gateway:mlflow_trace_ids`,
    `dreams.dreamers:dreamer_container`, `dreams.dreamers:credential_in`.

The modules, each named after the part it plays (the four roles, fleet, forge, board and gateway, and what
each must provide: docs/architecture.md):
  * config: everything read from .env, and the settings AgentHost refuses to start without;
  * state: the agents' record (agents.json), the Spec a caller sends, redaction and the audit log;
  * client: one JSON call to a service's HTTP API, and ApiError, the error it raises;
  * fleet: Docker (the names, the agent image, run(), the one-shot containers, the limits);
  * forge: Forgejo (each agent's user, SSH key, team and dreams repository, the forgejo/ source);
  * board: Multica (sign-in, each agent's runtime account and Multica agent, its claimed tasks, the multica/
    source);
  * gateway: wuji's tokens and the reads of MLflow (the mlflow source);
  * setup: the setup steps, in order, from the roles; provision() and repair; each agent's container env;
  * dreams: bedtime, the snapshot and its sources, the Dreamers, and the schedules;
  * app: the API and its lifespan; web: the browser UI.
"""
