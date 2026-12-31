# SPDX-License-Identifier: AGPL-3.0-only
"""The gateway: wuji, the model gateway (each agent's and each model Dreamer's token), and the reads of MLflow, where
wuji's traces are; the snapshot's first source, the agent's model calls."""
import json
import re
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

from agenthost.client import gone_is_fine, json_call
from agenthost.config import (
    DREAM_TRACES_MAX_MB, MLFLOW_URL, WUJI_ADMIN_TOKEN, WUJI_ADMIN_URL, WUJI_AGENT_URL, agent_secrets,
)
from agenthost.dreams.snapshot import Source, plural, size_text
from agenthost.state import (
    audit, credentials, dreamer_registry, dreamer_token_trouble, dreamer_tokens, lock, log, save, save_dreamer_tokens,
    scrub, state,
)


# --- The gateway's part in an agent's life (what every role offers: docs/architecture.md) ----------
CREDENTIAL = ("wuji", "wuji token")  # where the agent's record keeps it, and what it is called


def enroll(n: str, a: dict):
    """Its part of setup step 1: the agent's own wuji token, the only way it reaches a model."""
    if not a.get("wuji"):
        a["wuji"] = wuji_token(n)
        save()  # wuji shows the token once: keep it even if starting the container fails


def agent_env(n: str, a: dict) -> dict:
    return wuji_env(n, a)


def summary(a: dict) -> str:
    """Its words in step 1's detail."""
    return ", wuji token" if a.get("wuji") else ""


def retire(n: str, a: dict):
    wuji_revoke(n, a)


def archive(n: str):
    """On delete: nothing of the agent's is kept here to make read-only."""


# --- wuji --------------------------------------------------------------------
def wuji(method: str, path: str, body=None):
    """Call wuji's token admin API, at WUJI_ADMIN_URL (never its gateway, which has no /tokens). Errors become
    ApiError("wuji: ...") so they land in last_error."""
    return json_call("wuji", WUJI_ADMIN_URL, path, method, body, {"Authorization": f"Bearer {WUJI_ADMIN_TOKEN}"})


def wuji_revoke_token(token_id: str):
    """Revoke wuji token `token_id`. One already gone is fine."""
    with gone_is_fine():
        wuji("DELETE", f"/tokens/{urllib.parse.quote(token_id)}")


def wuji_token(n: str) -> dict:
    """Issue agent `n` its own wuji token. wuji shows the value only in this response."""
    t = wuji("POST", "/tokens", {"name": n})
    return {"id": t["id"], "token": t["token"]}


def wuji_revoke(n: str, a: dict):
    """Revoke the agent's wuji token on delete. Raises when it can't (the agent is then kept)."""
    wuji_revoke_token(a["wuji"]["id"])


def wuji_env(n: str, a: dict) -> dict:
    """Environment that sends every runtime's model calls through wuji: its address and token for codex and
    opencode, and Claude Code's base URL and token header. With them, each agent-held secret (the provider
    table's held_by = "agent", such as Claude Code's subscription login) that is set and that the agent's
    harness uses, by the name the table gives it (config.py's agent_secrets): no other agent gets it.

    codex and opencode are configured by entrypoint.sh (a provider in each one's global config, reading
    WUJI_URL and WUJI_TOKEN); the board's daemon sets OPENCODE_CONFIG_CONTENT itself. The token is sent as
    X-Wuji-Token, and wuji strips it before forwarding. The agent's name, in the header wuji names after the
    board, labels each call's trace in MLflow.
    """
    t = a.get("wuji")
    if not t:
        raise ValueError("wuji is not configured: set WUJI_URL and WUJI_ADMIN_TOKEN in .env")
    env = {"WUJI_URL": WUJI_AGENT_URL, "WUJI_TOKEN": t["token"]}
    env |= agent_secrets(a["spec"]["harness"])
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
                wuji_revoke_token(t["id"])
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
    """One call to MLflow's REST API (it has no login). Errors become ApiError("mlflow: ...")."""
    return json_call("mlflow", MLFLOW_URL, path + (f"?{urllib.parse.urlencode(query)}" if query else ""), method, body,
                     {"Accept": "application/json"}, timeout=60)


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
    each agent's token after it), never the agent tag, which the container sends about itself."""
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


# --- The snapshot's first source: the agent's model calls, from MLflow -------------------------
# An issue named in a call's trace (wuji tags it from a header the agent's runtime sends): an identifier or an id.
ISSUE_REF = re.compile(r"^(?:[A-Za-z][A-Za-z0-9]{0,15}-\d{1,9}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$")


def otlp(v: dict):
    """An OpenTelemetry AnyValue (how MLflow sends span attributes) as plain JSON."""
    if "kvlist_value" in v:
        return {kv["key"]: otlp(kv.get("value") or {}) for kv in v["kvlist_value"].get("values") or []}
    if "array_value" in v:
        return [otlp(x) for x in v["array_value"].get("values") or []]
    if "int_value" in v:
        return int(v["int_value"])
    for k in ("string_value", "bool_value", "double_value", "bytes_value"):
        if k in v:
            return v[k]
    return None


def trace_line(t: dict, experiments: dict) -> dict:
    """One model call, for mlflow/traces.jsonl: the trace's info, and its spans with their inputs and
    outputs in full (the info's own copies of them are cut at 250 characters, so they are left out)."""
    info = t.get("trace_info") or {}
    exp = ((info.get("trace_location") or {}).get("mlflow_experiment") or {}).get("experiment_id")
    spans = []
    for s in t.get("spans") or []:
        attrs = {a["key"]: otlp(a.get("value") or {}) for a in s.get("attributes") or [] if "key" in a}
        spans.append({"name": s.get("name"), "type": attrs.pop("mlflow.spanType", None),
                      "start_ns": int(s.get("start_time_unix_nano") or 0),
                      "end_ns": int(s.get("end_time_unix_nano") or 0), "status": (s.get("status") or {}).get("code"),
                      "inputs": attrs.pop("mlflow.spanInputs", None), "outputs": attrs.pop("mlflow.spanOutputs", None),
                      "attributes": attrs})
    return {"trace_id": info.get("trace_id"), "experiment": experiments.get(exp, exp),
            "request_time": info.get("request_time"), "execution_duration": info.get("execution_duration"),
            "state": info.get("state"), "tags": info.get("tags") or {},
            "metadata": {k: v for k, v in (info.get("trace_metadata") or {}).items()
                         if k not in ("mlflow.traceInputs", "mlflow.traceOutputs")},
            "spans": spans}


def snapshot_mlflow(n: str, d: dict, root: Path) -> dict:
    """mlflow/traces.jsonl: the agent's model calls in the window, oldest first, one JSON object per line,
    every credential AgentHost holds for it replaced by [REDACTED]. At most DREAM_TRACES_MAX_MB: past
    that the window's first calls are kept, and the manifest says how many there were."""
    experiments = mlflow_experiments()
    ids = mlflow_trace_ids(n, d["from"], d["to"], list(experiments))
    out, cap, secrets = root / "mlflow" / "traces.jsonl", DREAM_TRACES_MAX_MB * 2**20, credentials(state[n])
    out.parent.mkdir(parents=True, exist_ok=True)
    kept = size = redacted = 0
    truncated = False
    issues = d.setdefault("trace_issues", set())  # the issues its calls name (the board's source reads them)
    with out.open("w", encoding="utf-8") as f:
        for i in range(0, len(ids), 20):
            batch = mlflow_api("GET", "/api/3.0/mlflow/traces/batchGet",
                               query=[("trace_ids", x) for x in ids[i:i + 20]]) or {}
            got = {(t.get("trace_info") or {}).get("trace_id"): t for t in batch.get("traces") or []}
            for tid in ids[i:i + 20]:
                row = (trace_line(got[tid], experiments) if tid in got else
                       {"trace_id": tid, "error": "MLflow returned no trace for this id"})
                if isinstance(tag := (row.get("tags") or {}).get("multica.issue"), str) and ISSUE_REF.match(tag):
                    issues.add(tag)
                line, count = scrub(json.dumps(row, ensure_ascii=False), secrets)
                redacted += count
                if size + len(line.encode()) + 1 > cap:
                    truncated = True
                    break
                f.write(line + "\n")
                size, kept = size + len(line.encode()) + 1, kept + 1
            if truncated:
                break
    return {"file": "mlflow/traces.jsonl", "found": len(ids), "kept": kept, "bytes": size,
            "truncated": truncated, "redacted": redacted}


def mlflow_text(s: dict) -> str:
    text = f"{plural(s['kept'], 'model call')}, {size_text(s['bytes'])}"
    if s["truncated"]:
        text += (f"; truncated: the first {s['kept']} of {s['found']} in the window "
                 f"(AGENTHOST_DREAM_TRACES_MAX_MB is {DREAM_TRACES_MAX_MB})")
    return text


def mlflow_props(s: dict) -> list[str]:
    return [f"traces: {s['kept']}", f"traces_truncated: {'true' if s['truncated'] else 'false'}"] if "kept" in s else []


# The first source, and the only one a dream can't do without: the others read the issues its calls name.
SOURCES = (Source("mlflow", snapshot_mlflow, True, mlflow_text, mlflow_props, lambda: f"{DREAM_TRACES_MAX_MB} MB"),)
