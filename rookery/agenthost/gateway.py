# SPDX-License-Identifier: AGPL-3.0-only
"""wuji, the model gateway: each agent's and each model Dreamer's token, and the reads of MLflow, where wuji's traces
are."""
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from agenthost.config import CLAUDE_CODE_OAUTH_TOKEN, MLFLOW_URL, WUJI_ADMIN_TOKEN, WUJI_AGENT_URL, WUJI_URL
from agenthost.state import (
    audit, dreamer_registry, dreamer_token_trouble, dreamer_tokens, lock, log, save_dreamer_tokens, state,
)


# --- wuji --------------------------------------------------------------------
def wuji_configured() -> bool:
    return bool(WUJI_URL and WUJI_ADMIN_TOKEN)


def wuji(method: str, path: str, body=None):
    """Call wuji's admin API. Errors become ValueError("wuji: ...") so they land in last_error."""
    req = urllib.request.Request(
        f"{WUJI_URL}{path}", method=method, data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {WUJI_ADMIN_TOKEN}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        raise ValueError(f"wuji: {e.code} {e.reason}: {e.read()[:500].decode(errors='replace')}") from None
    except (urllib.error.URLError, OSError) as e:
        raise ValueError(f"wuji: cannot reach {WUJI_URL}: {getattr(e, 'reason', e)}") from None


def wuji_token(n: str) -> dict:
    """Issue agent `n` its own wuji token. wuji shows the value only in this response."""
    if not wuji_configured():
        raise ValueError("wuji is not configured: set WUJI_URL and WUJI_ADMIN_TOKEN in .env")
    t = wuji("POST", "/tokens", {"name": n})
    return {"id": t["id"], "token": t["token"]}


def wuji_revoke(n: str, a: dict):
    """Revoke the agent's wuji token on delete. Raises when it can't (the agent is then kept)."""
    try:
        wuji("DELETE", f"/tokens/{urllib.parse.quote(a['wuji']['id'])}")
    except ValueError as e:
        if not str(e).startswith("wuji: 404"):  # already gone
            raise


def wuji_env(n: str, a: dict) -> dict:
    """Environment that sends every runtime's model calls through wuji: its address and token for codex and
    opencode, and Claude Code's base URL, token header and subscription login.

    codex and opencode are configured by entrypoint.sh (a provider in each one's global config, reading
    WUJI_URL and WUJI_TOKEN); the Multica daemon sets OPENCODE_CONFIG_CONTENT itself. The token is sent as
    X-Wuji-Token, and wuji strips it before forwarding. X-Multica-Agent labels each call's trace in MLflow.
    """
    t = a.get("wuji")
    if not wuji_configured() or not t:
        raise ValueError("wuji is not configured: set WUJI_URL and WUJI_ADMIN_TOKEN in .env")
    env = {"WUJI_URL": WUJI_AGENT_URL, "WUJI_TOKEN": t["token"]}
    if CLAUDE_CODE_OAUTH_TOKEN:
        env |= {"CLAUDE_CODE_OAUTH_TOKEN": CLAUDE_CODE_OAUTH_TOKEN}
    env |= {"ANTHROPIC_BASE_URL": f"{WUJI_AGENT_URL}/gateway/anthropic",
            "ANTHROPIC_CUSTOM_HEADERS": f"X-Wuji-Token: {t['token']}\nX-Multica-Agent: {n}"}
    return env


# A model Dreamer's own token is named `dreamer:<name>`. An agent's token is named after the agent, and no
# agent's name has a `:` (Spec.name), so the two can never be confused: not by wuji, and not by the snapshot's
# filter on the `wuji.token` tag, which therefore never finds a Dreamer's calls.
DREAMER_TOKEN_PREFIX = "dreamer:"


def dreamer_token_name(name: str) -> str:
    return f"{DREAMER_TOKEN_PREFIX}{name}"


def dreamer_token(name: str) -> dict:
    """Dreamer `name`'s wuji token: the one AgentHost holds, else issued now (and kept, as wuji shows it only
    once). Raises ValueError when wuji can't issue it. Call with `lock` held."""
    if (t := dreamer_tokens.get(name)) and t.get("token"):
        return t
    if not wuji_configured():
        raise ValueError("wuji is not configured: set WUJI_URL and WUJI_ADMIN_TOKEN in .env")
    got = wuji("POST", "/tokens", {"name": dreamer_token_name(name)})
    dreamer_tokens[name] = t = {"id": got["id"], "name": dreamer_token_name(name), "token": got["token"]}
    save_dreamer_tokens()
    dreamer_token_trouble.pop(name, None)
    audit(f"dreamer-token-issue {name}", None)
    log.info("dreamer %s: wuji token %s issued", name, t["name"])
    return t


def dreamer_tokens_sync() -> list[str]:
    """Bring the model Dreamers' tokens in line with the registry and the agents' choices (AgentHost starting,
    Reload dreamers): a valid model Dreamer turned on for any agent has one (issued now if it hasn't, e.g. its
    folder came back after its token was revoked), and the token of a Dreamer gone from the folder, or no
    longer using a model, is revoked. An invalid Dreamer keeps its token: it doesn't run, and may be fixed.
    What fails is kept in dreamer_token_trouble, shown on the Dreamers page, and tried again next time."""
    problems = []
    with lock:
        on = {k for a in state.values() for k in (a.get("dreamers") or [])}
        for k, dr in sorted(dreamer_registry.items()):
            if dr.get("model") and not dr.get("error") and k in on and k not in dreamer_tokens:
                try:
                    dreamer_token(k)
                except (ValueError, KeyError, TypeError) as e:
                    dreamer_token_trouble[k] = f"its wuji token could not be issued: {e}"
                    problems.append(f"{k}: {dreamer_token_trouble[k]}")
        for k in list(dreamer_token_trouble):  # trouble issuing a token no Dreamer needs any more is over
            if k not in dreamer_tokens and (k not in on or not (dreamer_registry.get(k) or {}).get("model")):
                del dreamer_token_trouble[k]
        for k, t in sorted(dreamer_tokens.items()):
            dr = dreamer_registry.get(k)
            if dr is not None and (dr.get("error") or dr.get("model")):
                continue
            try:
                try:
                    wuji("DELETE", f"/tokens/{urllib.parse.quote(t['id'])}")
                except ValueError as e:
                    if not str(e).startswith("wuji: 404"):  # already gone
                        raise
            except ValueError as e:
                dreamer_token_trouble[k] = (f"its wuji token {t['name']} could not be revoked "
                                            f"({'gone from the folder' if dr is None else 'no longer uses a model'}): {e}")
                problems.append(f"{k}: {dreamer_token_trouble[k]}")
                continue
            del dreamer_tokens[k]
            dreamer_token_trouble.pop(k, None)
            save_dreamer_tokens()
            audit(f"dreamer-token-revoke {k}", None)
            log.info("dreamer %s: wuji token %s revoked (%s)", k, t["name"],
                     "gone from the folder" if dr is None else "no longer uses a model")
    for p in problems:
        log.warning("dreamer %s", p)
    return problems
def mlflow_api(method: str, path: str, body=None, query: list | None = None):
    """One call to MLflow's REST API (it has no login). Errors become ValueError("mlflow: ...")."""
    url = f"{MLFLOW_URL}{path}" + (f"?{urllib.parse.urlencode(query)}" if query else "")
    req = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        raise ValueError(f"mlflow: {e.code} {e.reason}: {e.read()[:500].decode(errors='replace')}") from None
    except (urllib.error.URLError, OSError) as e:
        raise ValueError(f"mlflow: cannot reach {MLFLOW_URL}: {getattr(e, 'reason', e)}") from None


def mlflow_experiments() -> dict[str, str]:
    """Every active experiment, id -> name (wuji's gateway endpoints each log to one)."""
    out, token = {}, None
    for _ in range(1000):
        page = mlflow_api("POST", "/api/2.0/mlflow/experiments/search",
                          {"max_results": 1000, **({"page_token": token} if token else {})}) or {}
        out |= {x["experiment_id"]: x.get("name", "") for x in page.get("experiments") or []}
        if not (token := page.get("next_page_token")):
            return out
    raise ValueError("mlflow: too many pages of experiments")


def mlflow_trace_ids(n: str, frm: datetime, to: datetime, experiments: list[str]) -> list[str]:
    """The ids of agent `n`'s traces that started in the window (`frm` excluded, `to` included), oldest
    first. Whose they are is the `wuji.token` tag: the name of the token wuji verified (AgentHost names
    each agent's token after it), never `multica.agent`, which the container sends about itself."""
    flt = (f"tags.`wuji.token` = '{n}' AND trace.timestamp_ms > {int(frm.timestamp() * 1000)} "
           f"AND trace.timestamp_ms <= {int(to.timestamp() * 1000)}")  # `n` is [a-z0-9-] (Spec.name)
    found = []
    for i in range(0, len(experiments), 100):
        locations = [{"type": "MLFLOW_EXPERIMENT", "mlflow_experiment": {"experiment_id": e}}
                     for e in experiments[i:i + 100]]
        token = None
        while True:
            page = mlflow_api("POST", "/api/3.0/mlflow/traces/search", {
                "locations": locations, "filter": flt, "max_results": 500, "order_by": ["timestamp_ms ASC"],
                **({"page_token": token} if token else {})}) or {}
            found += [(started(t.get("request_time")), t["trace_id"]) for t in page.get("traces") or []]
            if not (token := page.get("next_page_token")):
                break
    return [tid for _, tid in sorted(set(found))]


def started(request_time: str | None) -> datetime:
    try:
        return datetime.fromisoformat((request_time or "").replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
