# SPDX-License-Identifier: AGPL-3.0-only
"""Northworld's name rules, in one place: what an agent, a model, a variable and a
provider's secret may be called.

The provider table's checks (table.py) and the Rookery (rookery/agenthost) use these.
Three places can't import them, so they keep a copy, and test.sh and the Rookery's
tests check each copy equals this file:
  install.sh                    AGENT_NAME_RE, MODEL_NAME_RE, RESERVED_AGENT_NAMES, CONTAINER_PREFIX
  bootstrap/agents-init.py      AGENT_NAME, RESERVED_AGENT_NAMES, CONTAINER_PREFIX
  rookery/agenthost/web.py      the Add agent form's name `pattern` (HTML)

Standard library only.
"""
import re

# An agent's name. It also names its container, its Forgejo user and its Multica agent, and
# is its container's hostname (fleet.py's run()). Dreamers' folder names follow it too.
AGENT_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
# Names an agent may not take: every service name, network alias and container name in
# compose.yaml that is also an agent name (the domain's aliases, with dots, can't be). Docker
# adds an agent's hostname, its name, to the DNS names on the agents' network, so an agent
# called wuji-admin would take wuji's admin address there. Docker answers a container's name
# there too, so each service on that network has an explicit container_name (compose's
# default, northworld-<service>-1), listed here. test.sh keeps this equal to compose.yaml.
RESERVED_AGENT_NAMES = frozenset({
    "agent-door", "agents-init", "dreamers", "forgejo", "forgejo-init", "forgejo-volume", "front-door",
    "mlflow", "multica-api", "multica-init", "multica-web", "postgres", "rookery", "setup",
    "wuji", "wuji-admin", "northworld-agent-door-1", "northworld-wuji-1",
})
# The Rookery's container prefix (AGENTHOST_PREFIX; this is its default, and compose.yaml doesn't
# set it). Each agent's container is <prefix>-<name>, and Docker answers that name on the agents'
# network too, so an agent may not be called <prefix>-<anything>: agenthost-richard would take
# agent richard's container's name there. The Rookery checks its own prefix; install.sh and
# agents-init.py copy this one.
CONTAINER_PREFIX = "agenthost"

# A model's name, as its provider names it: an agent's --model, and a harness's default.
MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")

# An environment variable an agent is given (its env and secrets).
ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
# Variables an agent's env and secrets may not set. The second group is set by the Rookery
# itself (fleet.py's run()).
ENV_DENY = re.compile(r"^(LD_|DOCKER_|AGENTHOST_|PATH$|HOME$|USER$"
                      r"|MULTICA_TOKEN$|MULTICA_SERVER_URL$|FORGEJO_|GIT_EMAIL$|WUJI_)")

# A provider's secret: an environment variable name that starts with a letter...
SECRET_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
# ...and has a credential's shape. The Rookery shows an agent's `env` on its page and returns it
# from the API, so it refuses names that look like credentials there (LOOKS_SECRET); a provider's
# secret has to be one of those names, or the Rookery would treat it as plain settings.
SECRET_SHAPE = re.compile(r"(_KEY|_TOKEN|_SECRET)$")
LOOKS_SECRET = re.compile(SECRET_SHAPE.pattern + r"|PASSWORD")
# Names Northworld and its services use for their own settings. A provider's secret may not take
# one, and may not be a variable an agent's environment is built from. Not ENV_DENY: that guards
# what an agent may set, this what a provider's secret may be called.
SECRET_RESERVED_PREFIXES = ("NORTHWORLD_", "WUJI_", "AGENTHOST_", "FORGEJO_", "MULTICA_", "DOCKER_", "MLFLOW_", "LD_")
SECRET_RESERVED_NAMES = frozenset({"PATH", "HOME", "USER", "GIT_EMAIL"})
