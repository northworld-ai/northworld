# SPDX-License-Identifier: AGPL-3.0-only
"""Browser UI for AgentHost, mounted at /ui.

No JavaScript and no templates engine: every page is built below with html.escape.
Every action calls the same functions as the JSON API in app.py, so the UI
can't do anything the API can't, and every mutation is audited the same way.

Auth: the login form takes AGENTHOST_TOKEN and sets a signed, expiring session
cookie (HttpOnly, SameSite=Strict, and Secure when served over HTTPS). A request
that carries the API's own `Authorization: Bearer AGENTHOST_TOKEN` is logged in
too, so a reverse proxy that holds the token can sign its user in (Northworld's
front door does). POSTs from another origin are refused.
"""
import hashlib
import hmac
import re
import time
import urllib.parse
from datetime import datetime, timezone
from html import escape
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from pydantic import ValidationError

from agenthost import app as ah
from agenthost import dreams
from agenthost.board import CLAIMED, multica_configured
from agenthost.config import (
    DREAMERS_DIR, DREAMERS_PARALLEL, DREAMER_CPUS, DREAMER_MAX_TIMEOUT, DREAMER_MEMORY_MB, DREAMER_OUTPUT_MAX_KB,
    DREAMER_PIDS_LIMIT, DREAMER_TIMEOUT, DREAMS_MAX_MB, DREAM_DEADLINE, DREAM_EVERY_MAX_HOURS, DREAM_FIRST_HOURS,
    DREAM_FORGEJO_MAX_MB, DREAM_FREEZE, DREAM_LISTING_MAX_LINES, DREAM_LISTING_MAX_MB, DREAM_MULTICA_MAX_MB,
    DREAM_SCHEDULE_POLL, DREAM_SETTLE, DREAM_TRACES_MAX_MB, DREAM_TZ, DREAM_TZ_ERROR, DREAM_TZ_NAME,
    FORGEJO_DREAMS_ORG, FORGEJO_TEAM, HARNESSES, HOME_URL, MAX_AGENTS, MAX_CPUS, MAX_MEMORY_MB, MULTICA_WORKSPACE,
    PREFIX, SECRET_NAME, TOKEN, TOTAL_CPUS, TOTAL_MEMORY_MB,
)
from agenthost.dreams import dream_configured, parse_utc
from agenthost.dreams.bedtime import BEDTIME, manifest
from agenthost.dreams.dreamers import (
    BUILD_KEYS, COMPOSE_KEYS, DREAMER_OUTCOMES, DREAMER_RESERVED, DREAM_ENV, SERVICE_KEYS, X_DREAMER_KEYS,
    dreamers_view, duration_text,
)
from agenthost.dreams.schedules import Schedule
from agenthost.dreams.snapshot import SNAPSHOT_SOURCES
from agenthost.forge import DREAMS_README, dreams_configured, dreams_repo_name, team_configured
from agenthost.gateway import DREAMER_TOKEN_PREFIX, wuji_configured
from agenthost.state import Spec, audit, default_harness, state

ROOT = "/ui"
COOKIE = "agenthost_session"
SESSION_SECONDS = 8 * 3600
ASSETS = Path(__file__).parent / "ui"  # style.css: the Rookery's own rules
# Northworld's look: its tokens, fonts and icon, from the repository's theme/ (the image keeps that layout)
THEME = Path(__file__).resolve().parents[2] / "theme"
TOKENS_HERE = "/* web.py serves theme/northworld-tokens.css in place of this comment"  # in style.css
FONTS = ("ibm-plex-sans.woff2", "ibm-plex-mono-400.woff2", "ibm-plex-mono-500.woff2", "ibm-plex-mono-600.woff2")
PUBLIC = ("/login", "/style.css", "/favicon.svg", *(f"/fonts/{f}" for f in FONTS))  # the login page needs them, signed out
MARK = ('<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="5"/>'
        '<path d="M12 0v6M12 18v6M0 12h6M18 12h6"/></svg>')
KEY = hashlib.sha256(b"agenthost-ui-session:" + TOKEN.encode()).digest()
ACTIONS = {"start": ah.start_agent, "stop": ah.stop_agent, "restart": ah.restart_agent, "repair": ah.repair_agent,
           "dream": ah.dream_agent}
OK = {"created": "Agent added. Its setup steps below finish on their own; this page refreshes every 10 s.",
      "start": "Agent started.", "restart": "Agent restarted.",
      "stop": "Agent stopped. It stays stopped, also when AgentHost or Docker restarts, until you start it.",
      "repair": "Setup checked again; anything missing is being redone below.",
      "dream": "Dream started. Bedtime waits for the agent to finish its task, then stops it; Dreams below "
               "shows how far it got.",
      "delete": "Agent deleted.", "rebuild": "Image rebuilt.",
      "reload": "Dreamers read again from the dreamers folder.",
      "dreamers": "Dreamers saved. They run in this agent's next dream; its container is not touched.",
      "schedule": "Schedule saved. Dreams below shows when its next dream is due; its container is not touched."}
HELP = f"{ROOT}/dreaming"  # How dreaming works: the walkthrough, opened from the Dreamers page and each agent's Dreams
HELP_BUTTON = f'<a class="btn" href="{HELP}">How dreaming works</a>'
STEP_TITLES = {"rookery": "Container and credentials", "forgejo_team": "Forgejo team", "multica_agent": "Multica agent",
               "dreams": "Dreams repository"}

ui = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


# --- Session -----------------------------------------------------------------
def sign(expires: int) -> str:
    return f"{expires}.{hmac.new(KEY, str(expires).encode(), hashlib.sha256).hexdigest()}"


def by_bearer(req: Request) -> bool:
    """The API's credential, sent by a proxy that signs its user in. Browsers never send it
    on their own, and another site can't make them (it would need CORS, which this app has none of)."""
    return hmac.compare_digest(req.headers.get("authorization", "").encode(), f"Bearer {TOKEN}".encode())


def logged_in(req: Request) -> bool:
    if by_bearer(req):
        return True
    expires, _, _ = req.cookies.get(COOKIE, "").partition(".")
    return expires.isdigit() and int(expires) > time.time() and \
        hmac.compare_digest(req.cookies[COOKIE], sign(int(expires)))


@ui.middleware("http")
async def guard(req: Request, call_next):
    if req.method == "POST":  # SameSite=Strict already blocks cross-site cookies; this is belt and braces
        origin = req.headers.get("origin")
        if origin and urllib.parse.urlsplit(origin).netloc != req.headers.get("host"):
            return PlainTextResponse("cross-origin request refused", 403)
    if req.url.path.removeprefix(ROOT) not in PUBLIC and not logged_in(req):
        return RedirectResponse(f"{ROOT}/login", 303)
    resp = await call_next(req)
    resp.headers.update({"Content-Security-Policy": "default-src 'none'; style-src 'self'; img-src 'self'; font-src 'self'; "
                                                    "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
                         # Not no-referrer: with it, browsers send `Origin: null` on our own forms.
                         "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin",
                         "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})
    if req.url.path.removeprefix(ROOT).startswith("/fonts/") and resp.status_code == 200:
        resp.headers["Cache-Control"] = "max-age=86400"  # the same fonts every page; nothing private in them
    return resp


async def form(req: Request) -> dict[str, str]:
    body = (await req.body())[:200_000].decode(errors="replace")
    return {k: v[0] for k, v in urllib.parse.parse_qs(body, keep_blank_values=True).items()}


def https(req: Request) -> bool:
    return req.url.scheme == "https"


def go(path: str, ok: str | None = None) -> RedirectResponse:
    return RedirectResponse(f"{ROOT}{path}" + (f"?ok={ok}" if ok else ""), 303)


def problem(e: Exception) -> str:
    if isinstance(e, ValidationError):
        return "; ".join(f"{'.'.join(map(str, x['loc'])) or 'spec'}: {x['msg']}" for x in e.errors())
    if isinstance(e, HTTPException):
        return str(e.detail)
    return str(e)


# --- Rendering ---------------------------------------------------------------
def page(title: str, body: str, req: Request | None = None, error: str | None = None,
         refresh: str | None = None, status: int = 200) -> HTMLResponse:
    ok = OK.get(req.query_params.get("ok", "")) if req else None
    # No "Log out" when a proxy signs you in: it would sign you straight back in.
    logout = "" if req and by_bearer(req) else \
        f'<form method="post" action="{ROOT}/logout"><button>Log out</button></form>'
    nav = (f'<nav><a href="{ROOT}/">Agents</a> <a href="{ROOT}/new">Add agent</a> '
           f'<a href="{ROOT}/dreamers">Dreamers</a>{logout}</nav>'
           if req and logged_in(req) else "")
    return HTMLResponse(
        f'<!doctype html><html><head><meta charset="utf-8"><title>{escape(title)} · AgentHost</title>'
        f'<meta name="viewport" content="width=device-width">'
        + (f'<meta http-equiv="refresh" content="10;url={ROOT}{escape(refresh)}">' if refresh else "")
        + f'<link rel="icon" href="{ROOT}/favicon.svg" type="image/svg+xml">'
        f'<link rel="stylesheet" href="{ROOT}/style.css"></head><body><header>'
        + (f'<a class="mark" href="{escape(HOME_URL)}">{MARK}Northworld</a><span class="crumb">/</span>'
           f'<a class="app" href="{ROOT}/">AgentHost</a>' if HOME_URL else  # back to the stack's home page
           f'<a class="mark" href="{ROOT}/">{MARK}AgentHost</a>')
        + f'{nav}</header><main>'
        + (f'<p class="ok">{escape(ok)}</p>' if ok else "")
        + (f'<p class="err">{escape(error)}</p>' if error else "")
        + f"<h1>{escape(title)}</h1>{body}</main></body></html>", status)


def badge(status: str) -> str:
    return f'<span class="s s-{escape(status)}">{escape(status)}</span>'


def usage(v: dict) -> tuple[str, str]:
    u = v["usage"]
    cpu = f'{u["cpu_percent"]}% of {v["cpus"]:g}' if u else f'– of {v["cpus"]:g}'
    mem = f'{u["memory_mb"]:.0f} / {v["memory_mb"]} MB' if u else f'– / {v["memory_mb"]} MB'
    return cpu, mem


def buttons(name: str, status: str, repair: bool = False, deleting: bool = False) -> str:
    """An agent being deleted can only be deleted again (to finish revoking its credentials)."""
    acts = (["stop", "restart"] if status == "running" else ["start"]) + (["repair"] if repair else [])
    if deleting:
        acts = []
    n = escape(name)
    return " ".join(f'<a class="btn" href="{ROOT}/agents/{n}/{a}">{a}</a>' for a in [*acts, "delete"])


def setup_summary(v: dict) -> str:
    """The inventory's Setup cell: done, or how far it got."""
    su = v["setup"]
    if su["complete"]:
        return badge("done")
    done = sum(s["state"] == "done" for s in su["steps"])
    return badge("failed" if su["failed"] else "working") + f' {done} of {len(su["steps"])}'


def step_title(step: str, v: dict) -> str:
    extra = {"forgejo_team": FORGEJO_TEAM, "multica_agent": v.get("multica_agent") or "",
             "dreams": dreams_repo_name(v["name"])}.get(step, "")
    return escape(STEP_TITLES[step] + (f" {extra}" if extra else ""))


def setup_plan() -> str:
    """What adding an agent does, here: the steps this AgentHost is configured for."""
    team = (f"Its Forgejo user joins the team <code>{escape(FORGEJO_TEAM)}</code>, so it can work in "
            "that team's repositories." if team_configured() else
            "Forgejo team: off (<code>FORGEJO_TEAM</code> not set). Give its Forgejo user access yourself.")
    mul = ("It is registered in Multica: an agent of the same name in the workspace "
           f"<code>{escape(MULTICA_WORKSPACE)}</code>, on its own runtime, with the harness and model you "
           "choose below, ready to be assigned issues. Its daemon signs in with its own runtime account "
           "(a plain member of that workspace), not with AgentHost's token, and that account creates the "
           "agent: the runtime is its own and stays private. This finishes a minute or two "
           "after the container starts." if multica_configured() else
           "Multica agent: off (<code>MULTICA_WORKSPACE</code> not set). No agent gets a Multica daemon: "
           "AgentHost's own token never enters an agent container.")
    dreams = (f"Its dreams repository <code>{escape(FORGEJO_DREAMS_ORG)}/&lt;name&gt;</code> in Forgejo, which "
              "only AgentHost can write to, and a read-only copy of it in the container at <code>/dreams</code>."
              if dreams_configured() else
              "Dreams repository: off (<code>FORGEJO_DREAMS_TOKEN</code> not set). <code>/dreams</code> stays empty.")
    return ('<p class="muted">Adding an agent does every step for you, and the agent page shows each one:</p><ol>'
            "<li>Its container, its own Forgejo user with its SSH key (the key pair is made in its home; AgentHost "
            "registers the public key), its wuji token and its Multica runtime account.</li>"
            f"<li>{team}</li><li>{mul}</li><li>{dreams}</li></ol>"
            '<p class="muted">If a step fails, fix the cause and press Repair on the agent page: it redoes '
            "whatever is missing.</p>")


DREAM_BADGES = {"running": "working", "ok": "done", "skipped": "waiting", "failed": "failed"}


def dreams_section(v: dict) -> str:
    """The agent page's Dreams: the last dream (when, its window, its outcome or why it was skipped), where
    the next one starts, and Dream now."""
    d, n = v["dream"], escape(v["name"])
    if not d["on"]:
        return ('<h2>Dreams</h2><p class="muted">Off on this AgentHost: dreams need <code>MLFLOW_URL</code> and the '
                "dreams repository (<code>FORGEJO_DREAMS_TOKEN</code>).</p>" + f"<p>{HELP_BUTTON}</p>")
    last = d["last"]
    rows = []
    if last:
        st = last.get("state") or "–"
        when = last.get("finished") or last.get("started") or "–"
        rows += [("Last dream", f'<span class="s s-{DREAM_BADGES.get(st, "waiting")}">{escape(st)}</span> '
                                + escape(last.get("id") or when)
                                + (f' · {escape(last["step"])}' if st == "running" and last.get("step") else "")),
                 ("Started", escape(last.get("started") or "–")),
                 ("Window", escape(f'{last.get("from") or "–"} → {last.get("to") or "–"}')),
                 ("Outcome", escape(last.get("detail") or ("under way" if st == "running" else "–")))]
        if last.get("dreamers"):
            rows.append(("Dreamers", "<br>".join(escape(f"{k}: {t}") for k, t in last["dreamers"].items())))
    else:
        rows.append(("Last dream", "none yet"))
    rows.append(("Next window starts", escape(d["next_from"] or f"{DREAM_FIRST_HOURS:g} h before its first dream")))
    rows += schedule_rows(d["schedule"])
    button = (f'<p class="muted">Dreaming: Start, Restart, Repair and Delete wait until it is over.</p><p>{HELP_BUTTON}</p>'
              if d["running"] else f'<p><a class="btn" href="{ROOT}/agents/{n}/dream">Dream now</a> {HELP_BUTTON}</p>')
    return ("<h2>Dreams</h2><table>" + "".join(f"<tr><th>{k}</th><td>{val}</td></tr>" for k, val in rows)
            + "</table>" + button + schedule_form(v) + dreamers_form(v))


def local_time(t: str) -> str:
    """A UTC time as the agent page shows it: UTC, and in AGENTHOST_DREAM_TZ when that isn't UTC."""
    if DREAM_TZ_NAME == "UTC":
        return t
    return f"{t} ({parse_utc(t).astimezone(DREAM_TZ).strftime('%Y-%m-%d %H:%M')} {DREAM_TZ_NAME})"


def schedule_rows(sch: dict | None) -> list[tuple[str, str]]:
    """The agent's schedule, its next planned dream, and what its last due time did."""
    if not sch:
        return [("Schedule", "off: it dreams only on Dream now")]
    rows = [("Schedule", escape(sch["text"])), ("Next planned dream", escape(local_time(sch["next"])))]
    if tick := sch.get("tick"):
        st = tick.get("state") or "–"
        badge = DREAM_BADGES.get("running" if st == "started" else st, "waiting")
        text = " ".join(filter(None, [
            {"started": "its dream is under way"}.get(st, tick.get("detail") or ""),
            tick.get("missed") and (f"(AgentHost wasn't running at this time and {tick['missed']} more: one dream "
                                    f"for all {tick['missed'] + 1})")]))
        rows.append(("Last planned dream", f'<span class="s s-{badge}">{escape(st)}</span> '
                                           f'{escape(local_time(tick["at"]))}' + (f" · {escape(text)}" if text else "")))
    return rows


def schedule_form(v: dict) -> str:
    """Off, every N hours, or daily at a time (in AGENTHOST_DREAM_TZ). Radio buttons: no JavaScript."""
    n, sch = escape(v["name"]), v["dream"]["schedule"] or {}
    kind = "every" if sch.get("every_hours") else "daily" if sch.get("daily_at") else "off"

    def radio(k: str) -> str:
        return f'<input type="radio" name="kind" value="{k}"{" checked" if kind == k else ""}>'
    return (f'<form method="post" action="{ROOT}/agents/{n}/schedule" class="card"><p><b>Schedule</b></p>'
            '<p class="muted">Dreams on its own, the same as Dream now: a busy agent is never interrupted (that '
            'dream is skipped at the deadline), one you stopped stays stopped, and a time that finds a dream '
            'running is skipped. After AgentHost was down it dreams once, not once for each time it missed. '
            "Changing this doesn't touch its container.</p>"
            f'<label class="check">{radio("off")} Off</label>'
            f'<label class="check">{radio("every")} Every <input type="number" name="hours" min="1" '
            f'max="{DREAM_EVERY_MAX_HOURS}" value="{sch.get("every_hours") or 24}"> hours, from when you save</label>'
            f'<label class="check">{radio("daily")} Daily at <input type="time" name="at" '
            f'value="{escape(sch.get("daily_at") or "03:00")}"> {escape(DREAM_TZ_NAME)}</label>'
            + (f'<p class="err">{escape(DREAM_TZ_ERROR)}</p>' if DREAM_TZ_ERROR else "")
            + '<button>Save schedule</button></form>')


def dreamers_form(v: dict) -> str:
    """One checkbox per Dreamer: valid ones can be turned on; one that is on but gone from the folder
    (missing) or no longer valid stays listed, checked, so it can be turned off."""
    n = escape(v["name"])
    boxes = []
    for x in v["dreamers"]:
        usable = x["state"] == "ok" or x["on"]
        note = {"missing": ' <span class="s s-failed">missing</span> gone from the dreamers folder: its dreams '
                           "skip it",
                "invalid": f' <span class="s s-failed">invalid</span> {escape(x.get("error", ""))}'}.get(x["state"], "")
        if x.get("model"):
            note += ' <small class="muted">uses a model, with a wuji token of its own</small>'
        boxes.append(f'<label class="check"><input type="checkbox" name="on" value="{escape(x["name"])}"'
                     f'{" checked" if x["on"] else ""}{"" if usable else " disabled"}> <b>{escape(x["name"])}</b> '
                     f'{escape(x["title"]) if x["title"] != x["name"] else ""}{note}</label>')
    if not boxes:
        return (f'<p class="muted">No Dreamers in <code>{escape(str(DREAMERS_DIR))}</code>: a dream records only '
                f'its <code>bedtime.md</code>. See <a href="{ROOT}/dreamers">Dreamers</a>.</p>')
    return (f'<form method="post" action="{ROOT}/agents/{n}/dreamers" class="card">'
            '<p><b>Dreamers</b></p><p class="muted">Each Dreamer turned on reads this agent\'s snapshot in its next dreams and writes one '
            'file next to <code>bedtime.md</code>. Changing this doesn\'t touch its container.</p>'
            + "".join(boxes) + '<button>Save Dreamers</button></form>')


def harness_label(v: dict) -> str:
    h = HARNESSES.get(v.get("harness") or "", {})
    return escape(f'{h.get("title", v.get("harness") or "–")} · {v.get("model") or "–"}')


def harness_fields(v: dict) -> str:
    """Harness (every one in HARNESSES; those this AgentHost can't run are disabled) and model."""
    chosen = v.get("harness") or default_harness()
    opts = "".join(
        f'<option value="{escape(k)}"{" selected" if k == chosen else ""}{"" if h["ready"]() else " disabled"}>'
        f'{escape(h["title"])}{"" if h["ready"]() else " (needs " + escape(h["needs"]) + ")"}</option>'
        for k, h in HARNESSES.items())
    defaults = ", ".join(f'<code>{escape(h["model"])}</code> for {escape(h["title"])}' for h in HARNESSES.values())
    return (f'<label>Harness <select name="harness">{opts}</select><small>What runs its Multica tasks.</small>'
            f'</label><label>Model <input name="model" value="{escape(v.get("model", ""))}" '
            'placeholder="the harness\'s default" maxlength="128">'
            f"<small>The provider's own model name; wuji serves every model its providers offer. Empty: "
            f"{defaults}. You can change it in Multica later.</small></label>")


def kv_lines(d: dict) -> str:
    return "\n".join(f"{k}={v}" for k, v in d.items())


def parse_kv(text: str, what: str) -> dict[str, str]:
    out = {}
    for i, line in enumerate(text.splitlines(), 1):
        if line.strip():
            k, sep, v = line.partition("=")
            if not sep:
                raise ValueError(f"{what} line {i}: expected NAME=value")
            out[k.strip()] = v
    return out


# --- Pages -------------------------------------------------------------------
@ui.get("/style.css")
def style():
    """style.css with Northworld's tokens in place of its TOKENS_HERE comment, from their first rule on."""
    head, _, rest = (ASSETS / "style.css").read_text().partition(TOKENS_HERE)
    tokens = (THEME / "northworld-tokens.css").read_text().split("*/\n\n", 1)[1]  # without its header comment
    return Response(head + tokens + rest.split("*/\n", 1)[1], media_type="text/css")


@ui.get("/favicon.svg")
def favicon():
    return Response((THEME / "forgejo-favicon.svg").read_text(), media_type="image/svg+xml")  # Forgejo's too


@ui.get("/fonts/{name}")
def font(name: str):
    if name not in FONTS:  # only these files, never a path
        raise HTTPException(404)
    return Response((THEME / "fonts" / name).read_bytes(), media_type="font/woff2")


@ui.get("/login")
def login_page(req: Request, error: str | None = None):
    return page("Log in", f'<form method="post" action="{ROOT}/login" class="card">'
                          '<label>Token <input type="password" name="token" autofocus required '
                          'autocomplete="current-password"></label><button>Log in</button></form>',
                req, error, status=401 if error else 200)


@ui.post("/login")
async def login(req: Request):
    if not hmac.compare_digest((await form(req)).get("token", "").encode(), TOKEN.encode()):
        audit("ui-login-failed", None, "bad token")
        return login_page(req, "Wrong token.")
    audit("ui-login", None)
    resp = go("/")
    # Secure only over HTTPS: browsers drop Secure cookies set over plain http (except localhost).
    resp.set_cookie(COOKIE, sign(int(time.time()) + SESSION_SECONDS), max_age=SESSION_SECONDS,
                    path=ROOT, secure=https(req), httponly=True, samesite="strict")
    return resp


@ui.post("/logout")
def logout(req: Request):
    resp = RedirectResponse(f"{ROOT}/login", 303)
    resp.delete_cookie(COOKIE, path=ROOT, secure=https(req), httponly=True, samesite="strict")
    return resp


@ui.get("/")
async def inventory(req: Request):
    agents = await run_in_threadpool(ah.list_agents)
    rows = "".join(
        f'<tr><td><a href="{ROOT}/agents/{escape(v["name"])}">{escape(v["name"])}</a></td>'
        f'<td>{badge(v["status"])}{" ⚠" if v["last_error"] else ""}</td>'
        + "".join(f"<td>{c}</td>" for c in usage(v))
        + f'<td>{harness_label(v)}</td><td>{setup_summary(v)}</td><td>{escape(v["forgejo_user"] or "–")}</td>'
        f'<td>{buttons(v["name"], v["status"], not v["setup"]["complete"], v["deleting"])}</td></tr>'
        for v in agents)
    used_cpu = sum(v["cpus"] for v in agents)
    used_mem = sum(v["memory_mb"] for v in agents)
    body = (f'<p class="muted">{len(agents)} of {MAX_AGENTS} agents · {used_cpu:g} of {TOTAL_CPUS:g} CPUs · '
            f'{used_mem} of {TOTAL_MEMORY_MB} MB reserved. Refreshes every 10 s.</p>'
            '<table><tr><th>Name</th><th>Status</th><th>CPU</th><th>Memory</th><th>Harness · model</th>'
            '<th>Setup</th><th>Forgejo user</th><th></th></tr>'
            + (rows or '<tr><td colspan="8" class="muted">No agents yet.</td></tr>') + "</table>"
            f'<p><a class="btn" href="{ROOT}/new">Add agent</a> '
            f'<a class="btn" href="{ROOT}/images/rebuild">Rebuild image</a></p>')
    return page("Agents", body, req, refresh="/")


@ui.get("/new")
def new_page(req: Request, values: dict | None = None, error: str | None = None):
    # Credentials are never filled back in.
    v = {"name": "", "cpus": "1", "memory_mb": "2048", "env": "", **(values or {})}
    wuji_note = ("" if wuji_configured() else
                 '<p class="err">wuji is not configured on this AgentHost: set <code>WUJI_URL</code> and '
                 '<code>WUJI_ADMIN_TOKEN</code> in its <code>.env</code>. Agents cannot start without it.</p>')
    body = (wuji_note + setup_plan() + f'<form method="post" action="{ROOT}/new" class="card">'
            f'<label>Name <input name="name" value="{escape(v["name"])}" required pattern="[a-z0-9][a-z0-9\\-]{{0,30}}">'
            '<small>Lowercase letters, digits and dashes. Also names its Forgejo user.</small></label>'
            f'<label>CPUs <input name="cpus" type="number" step="0.25" min="0.25" max="{MAX_CPUS:g}" '
            f'value="{escape(v["cpus"])}" required><small>Max {MAX_CPUS:g} per agent.</small></label>'
            f'<label>Memory (MB) <input name="memory_mb" type="number" step="256" min="256" max="{MAX_MEMORY_MB}" '
            f'value="{escape(v["memory_mb"])}" required><small>Max {MAX_MEMORY_MB} per agent.</small></label>'
            + harness_fields(v) +
            '<p class="muted">Every model call goes through wuji to MLflow, whatever the harness. AgentHost '
            'issues this agent its own wuji token, revokes it on delete, and hands Claude Code the subscription '
            'login from its <code>.env</code>.</p>'
            '<label>Environment <textarea name="env" rows="3" placeholder="FOO=bar">'
            f'{escape(v["env"])}</textarea><small>Optional. One NAME=value per line. Shown on the agent page, so '
            'keys, tokens and passwords are refused here.</small></label>'
            '<label>Credentials <textarea name="secrets" rows="3" placeholder="OPENAI_API_KEY=…" '
            'autocomplete="off"></textarea><small>Optional. One NAME=value per line. Write-only: after saving, '
            'only the names are ever shown.</small></label>'
            '<button>Add agent</button></form>')
    return page("Add agent", body, req, error, status=422 if error else 200)


@ui.post("/new")
async def create(req: Request):
    f = await form(req)
    try:
        env = parse_kv(f.get("env", ""), "Environment")
        if bad := [k for k in env if SECRET_NAME.search(k)]:
            raise ValueError(f"Environment: {bad[0]} looks like a credential. Put this under Credentials: "
                             "Environment is shown on the agent page.")
        spec = Spec(name=f.get("name", ""), cpus=f.get("cpus", ""), memory_mb=f.get("memory_mb", ""),
                       harness=f.get("harness") or None, model=f.get("model", "").strip() or None,
                       env=env, secrets=parse_kv(f.get("secrets", ""), "Credentials"))
        await run_in_threadpool(ah.create_agent, spec)
    except HTTPException as e:
        if e.status_code == 502 and f.get("name") in state:  # kept, with last_error: show it there
            return go(f"/agents/{f['name']}")
        return new_page(req, redisplay(f), problem(e))
    except (ValidationError, ValueError) as e:
        return new_page(req, redisplay(f), problem(e))
    return go(f"/agents/{spec.name}", "created")


def redisplay(f: dict) -> dict:
    """Form values safe to send back with an error: no credential fields, and no Environment line whose
    name looks secret (the guard above refuses those, so they'd otherwise be echoed right back)."""
    env = "\n".join(line for line in f.get("env", "").splitlines()
                    if not SECRET_NAME.search(line.partition("=")[0].strip()))
    return {k: v for k, v in f.items() if k != "secrets"} | {"env": env}


@ui.get("/agents/{name}")
async def detail(req: Request, name: str):
    try:
        v = await run_in_threadpool(ah.get_agent, name)
    except HTTPException as e:
        return page("Not found", "", req, problem(e), status=e.status_code)
    cpu, mem = usage(v)
    rows = [("Status", badge(v["status"])), ("Model calls", "wuji → MLflow" if v["wuji"] else "– (no wuji token yet)"),
            ("Harness · model", harness_label(v)), ("CPU", cpu), ("Memory", mem),
            ("Forgejo user", escape(v["forgejo_user"] or "–")),
            ("Multica account", escape(v["multica_account"] or "–")),
            ("Environment", f'<pre>{escape(kv_lines(v["env"])) or "–"}</pre>'),
            ("Credentials", escape(", ".join(v["secrets"])) or "–")]
    err = (f'<div class="err"><b>Last error</b><pre>{escape(v["last_error"])}</pre>'
           + ("Its credentials could not all be revoked yet. Fix the cause, then press Delete again.</div>"
              if v["deleting"] else "Fix the cause (e.g. capacity, Forgejo, image build), then press Repair.</div>")
           if v["last_error"] else "")
    su = v["setup"]
    steps = "".join(f'<tr><th>{i}. {step_title(s["step"], v)}</th>'
                    f'<td>{badge(s["state"])} {escape(s["detail"])}</td></tr>' for i, s in enumerate(su["steps"], 1))
    ready = ('<p class="ok">Set up: ' + (f'assign {escape(v["multica_agent"])} an issue in Multica.</p>'
                                        if v["multica_agent"] else "every step is done.</p>")
             if su["complete"] else
             '<p class="muted">Not set up yet. Steps that are working finish on their own; Repair redoes '
             "any that failed or went missing.</p>")
    body = (err + "<h2>Setup</h2>" + ready + "<table>" + steps + "</table>" + dreams_section(v) + "<h2>Agent</h2>"
            "<table>" + "".join(f"<tr><th>{k}</th><td>{val}</td></tr>" for k, val in rows) + "</table>"
            f"<p>{buttons(name, v['status'], repair=True, deleting=v['deleting'])}</p>")
    return page(name, body, req, refresh=f"/agents/{name}")


def dreamer_token(x: dict) -> str:
    """A model Dreamer's own wuji token, as the Dreamers page shows it: its name and state, never its value."""
    t = x.get("token")
    if not t:
        return ""
    what = ("issued" if t["issued"] else "issued when it is first turned on for an agent") if x.get("model") \
        else "to be revoked: it no longer uses a model"
    return (f'<br><small>Uses a model through wuji, as <code>{escape(t["name"])}</code>: {escape(what)}</small>'
            + (f'<br><span class="err">{escape(t["trouble"])}</span>' if t.get("trouble") else ""))


def dreamer_row(x: dict) -> str:
    state = (badge("failed") + " " + escape(x["error"])) if x["error"] else (badge("done") + " " + escape(x["about"] or ""))
    state += dreamer_token(x)
    services = "<br>".join(escape(f"{svc}: {s['image']}") + (" (built here)" if s["built"] else "")
                           for svc, s in x["services"].items()) or "–"
    limit = "–" if x["error"] else escape(duration_text(x["timeout"]))
    return (f'<tr><td><b>{escape(x["name"])}</b><br><small>{escape(x["title"] or "")}</small></td><td>{state}</td>'
            f'<td>{limit}</td><td>{services}</td><td>{escape(", ".join(x["on_for"])) or "–"}</td></tr>')


@ui.get("/dreamers")
async def dreamers_page(req: Request):
    r = await run_in_threadpool(dreamers_view)
    rows = "".join(dreamer_row(x) for x in r["dreamers"])
    body = (f'<p class="muted">Dreamers are folders in <code>{escape(r["dir"])}</code> '
            "(<code>AGENTHOST_DREAMERS_DIR</code>), each with a <code>compose.yaml</code>. They were read "
            f'{escape(r["read"] or "never")}; add, change or remove a folder, then press Reload dreamers. '
            "Turn them on for an agent on its page.</p>"
            f"<p>{HELP_BUTTON}</p>"
            + (f'<p class="err">{escape(r["error"])}</p>' if r["error"] else "")
            + '<table><tr><th>Dreamer</th><th>State</th><th>Time limit</th><th>Services</th><th>On for</th></tr>'
            + (rows or '<tr><td colspan="5" class="muted">No Dreamers in the folder.</td></tr>') + "</table>"
            + "".join(f'<p class="err">{escape(u["dreamer"])} is gone from the folder, but its wuji token '
                      f'<code>{escape(u["name"])}</code> is not revoked yet: {escape(u["trouble"] or "")} '
                      "Reload tries again.</p>" for u in r["unrevoked"])
            + f'<form method="post" action="{ROOT}/dreamers/reload"><button>Reload dreamers</button></form>'
            '<p class="muted">The Rookery reads each compose file itself and never hands it to Docker. A service may '
            "only have <code>" + "</code>, <code>".join(SERVICE_KEYS) + "</code>; anything else is refused, and "
            "that Dreamer can't be turned on. Every container is made from the Rookery's own template: uid 1000, no "
            "capabilities, a read-only root filesystem, limits, a time limit, and a network that reaches nothing "
            "outside its run.</p>"
            '<p class="muted">A Dreamer with <code>x-dreamer.model: true</code> uses a model: its <code>dreamer</code> '
            "service, and only it, also gets a wuji token of its own (<code>dreamer:&lt;name&gt;</code>, issued when it "
            "is first turned on, revoked once it is gone from the folder), <code>WUJI_URL</code>, and the agents' "
            "network, where it reaches what an agent reaches. Its calls are its own in MLflow, so no agent's snapshot "
            "holds them.</p>")
    return page("Dreamers", body, req)


@ui.post("/dreamers/reload")
async def dreamers_reload(req: Request):
    await run_in_threadpool(ah.reload_dreamers)
    return go("/dreamers", "reload")


# --- How dreaming works ------------------------------------------------------------
# The walkthrough behind the "How dreaming works" button: how a dream runs and how it shows up for the agent,
# not what Dreamers conclude. Every value that lives in app.py (the deadline, the settle wait, the limits, the
# compose keys, the outcome names, bedtime's steps, the snapshot's sources) is read from there when the page
# is made, never typed here, and tests/test_help.py fails if they drift. The example bedtime.md is made by
# app.py's own manifest(). Diagrams are HTML and inline SVG styled by style.css: the page loads nothing but
# /ui/style.css and its fonts. The live parts (dreams on or off here, the Dreamers in the folder) only read.

# Compose keys the gate refuses, shown as examples (anything outside SERVICE_KEYS is refused; the tests check
# that each of these is).
REFUSED_EXAMPLES = ("volumes", "privileged", "cap_add", "network_mode", "ports", "devices", "user")
REFUSED_TOP_EXAMPLES = ("networks", "volumes", "secrets", "configs")
# What each of a Dreamer's outcomes (DREAMER_OUTCOMES) means, and its badge.
OUTCOME_TEXT = {
    "ok": ("done", "It exited 0 and left one file that passed every check. It is committed as "
                   "<code>&lt;dream&gt;/&lt;dreamer&gt;.md</code>, in the same commit as <code>bedtime.md</code>."),
    "nothing": ("nothing", "It exited 0 and left nothing: nothing to say this time. Nothing is committed for it."),
    "failed": ("failed", "<code>failed: &lt;why&gt;</code>: it exited non-zero, ran past its time limit, or its "
                         "file failed a check. Nothing of it is committed."),
    "skipped": ("waiting", "<code>skipped: missing</code> or <code>skipped: invalid (&lt;why&gt;)</code>: it is turned "
                           "on for the agent, but is gone from the dreamers folder, or no longer valid. It didn't run."),
}
# A whole dream's outcome on the agent page (DREAM_BADGES), and what it means.
DREAM_OUTCOME_TEXT = {
    "running": "under way; the page shows which step it is at.",
    "ok": "recorded: one commit, and the window moved. A Dreamer that failed fails only itself.",
    "skipped": "the agent was still busy at the deadline. Nothing recorded; the window stays.",
    "failed": "a step failed (MLflow or Forgejo down, say). Nothing recorded; the window stays.",
}
# The snapshot's sources (SNAPSHOT_SOURCES), by name: where their files go and what they hold.
SOURCE_TEXT = {
    "mlflow": ("mlflow/traces.jsonl", "Its model calls in the window, oldest first, one JSON object per line, with "
                                      "their inputs and outputs. Picked by the <code>wuji.token</code> tag."),
    "multica": ("multica/", "The Multica issues it took part in (assigned, commented on, or named by its calls), "
                            "one file each with its comments, and <code>index.json</code> saying why each is in."),
    "forgejo": ("forgejo/", "The PRs its Forgejo user opened that moved in the window, with their commits, reviews "
                            "and comments, and <code>index.json</code>."),
    "home": ("home/listing.txt", "A listing of its home folder: modified time, size and path. Names only, never what "
                                 "a file holds; caches and dependency trees are named but not walked."),
}


def tt(x) -> str:
    return f"<code>{escape(str(x))}</code>"


def tts(xs) -> str:
    return ", ".join(tt(x) for x in xs)


def deadline_text() -> str:
    return f"{DREAM_DEADLINE / 60:g} min"


def source_cap(name: str) -> str:
    return {"mlflow": f"{DREAM_TRACES_MAX_MB} MB", "multica": f"{DREAM_MULTICA_MAX_MB} MB",
            "forgejo": f"{DREAM_FORGEJO_MAX_MB} MB",
            "home": f"{DREAM_LISTING_MAX_LINES} lines, {DREAM_LISTING_MAX_MB} MB"}.get(name, "–")


def flow(boxes) -> str:
    """A row of boxes joined by arrows (a column on a narrow screen): (label, what, detail, lit)."""
    return '<div class="flow">' + "".join(
        f'<div class="box{" lit" if lit else ""}"><span class="k">{escape(k)}</span><b>{what}</b><small>{small}</small></div>'
        for k, what, small, lit in boxes) + "</div>"


def points(items) -> str:
    """A list of (bold lead, rest) points, as the deck has them."""
    return '<ul class="dash">' + "".join(f"<li><b>{lead}</b> {rest}</li>" for lead, rest in items) + "</ul>"


def sample_dream() -> tuple[str, str]:
    """An example dream, made by app.py's own code: its folder's name (dream_id) and its bedtime.md (manifest).
    The numbers are made up; the shape is the real one."""
    to = datetime(2026, 12, 31, 4, 12, tzinfo=timezone.utc)
    frm = datetime(2026, 12, 30, 22, 40, 12, tzinfo=timezone.utc)
    files = {"files": 1, "truncated": False, "redacted": 0}
    examples = {
        "mlflow": {"file": "mlflow/traces.jsonl", "found": 412, "kept": 412, "bytes": 3_461_120, "truncated": False,
                   "redacted": 1},
        "multica": files | {"file": "multica/index.json", "files": 4, "bytes": 48_310, "issues": 3, "kept": 3,
                            "comments": 17, "unreadable": 0, "scanned": 41, "scan_full": False, "assigned": 2,
                            "commented": 3, "no_agent": None, "most": False},
        "forgejo": files | {"file": "forgejo/index.json", "files": 3, "bytes": 30_904, "pulls": 2, "kept": 2,
                            "commits": 5, "reviews": 3, "unreadable": 0, "most": False},
        "home": files | {"file": "home/listing.txt", "bytes": 214_016, "lines": 3120},
    }
    d = {"id": dreams.dream_id(to), "from": frm, "to": to, "stop": "it was idle after 42 s, so it was stopped",
         "sources": {name: examples.get(name, {"off": "an example"}) for name, _, _ in SNAPSHOT_SOURCES},
         "dreamers": {"activity": {"outcome": "ok", "file": "activity.md"},
                      "summary": {"outcome": "ok", "file": "summary.md"}, "doubt": {"outcome": "nothing"}}}
    return d["id"], manifest("richard", d)


def help_lanes() -> str:
    """One dream as swimlanes: a column per step (bedtime's steps from BEDTIME, after the start and before
    the wake), a row per party. A step this page doesn't know yet is shown with its docstring's first line."""
    steps = ["start", *(title for title, _ in BEDTIME), "wake"]
    known = {
        "start": {"Rookery": ("Dream now", "or the agent's schedule")},
        "stop safely": {"Agent": ("finishes its task", "never interrupted"),
                        "Rookery": ("waits until idle", "then stops it")},
        "let traces settle": {"Rookery": ("waits", f"{DREAM_SETTLE:g} s for wuji's tags")},
        "snapshot": {"Rookery": ("takes the snapshot", "static files, no logins")},
        "dreamers": {"Dreamers": ("each one turned on", f"at most {DREAMERS_PARALLEL} at once"),
                     "Rookery": ("checks each output", "text, size, no credentials")},
        "record the dream": {"Forgejo · /dreams": ("one commit", "copied to /dreams")},
        "wake": {"Agent": ("started again", "if it was running"), "Rookery": ("cleans up", "deletes the snapshot")},
    }
    for title, fn in BEDTIME:
        if title not in known:
            doc = (fn.__doc__ or "").strip().split("\n")[0]
            known[title] = {"Rookery": (title, doc)}

    def cell(lane: str, step: str) -> str:
        if not (b := known[step].get(lane)):
            return "<td></td>"
        return f'<td><div class="box lit"><b>{escape(b[0])}</b><small>{escape(b[1])}</small></div></td>'
    head = "<tr><th></th>" + "".join(f"<th>{i}. {escape(s)}</th>" for i, s in enumerate(steps, 1)) + "</tr>"
    asleep = len(steps) - 3  # every step after "stop safely" and before "wake"
    agent = ("<tr><th>Agent</th>" + cell("Agent", "start") + cell("Agent", steps[1])
             + f'<td colspan="{asleep}"><div class="box asleep"><b>asleep</b><small>new tasks wait in Multica until '
             "it is started again</small></div></td>" + cell("Agent", "wake") + "</tr>")
    rows = "".join(f"<tr><th>{escape(lane)}</th>" + "".join(cell(lane, s) for s in steps) + "</tr>"
                   for lane in ("Rookery", "Dreamers", "Forgejo · /dreams"))
    return f'<div class="scroll"><table class="lanes">{head}{agent}{rows}</table></div>'


def help_window_svg() -> str:
    return ('<svg class="dg" viewBox="0 0 560 120" role="img" aria-label="Three dreams on a time line: the second is '
            'skipped, so the third one\'s window runs from the first one\'s end to its own stop">'
            '<text class="lit mid" x="270" y="22">dream 3\'s window: from → to</text>'
            '<line class="axis" x1="8" y1="56" x2="552" y2="56"/>'
            '<rect class="win" x="60" y="48" width="420" height="16"/>'
            '<line class="tick" x1="60" y1="38" x2="60" y2="74"/>'
            '<line class="tick bad" x1="270" y1="38" x2="270" y2="74"/>'
            '<line class="tick" x1="480" y1="38" x2="480" y2="74"/>'
            '<text class="mid" x="60" y="94">dream 1 · ok</text>'
            '<text class="mid bad" x="270" y="94">dream 2 · skipped</text>'
            '<text class="mid" x="480" y="94">dream 3 · ok</text>'
            '<text class="mid faint" x="270" y="114">a skipped dream doesn\'t move the window</text></svg>')


def help_sections(dv: dict) -> list[tuple[str, str, str]]:
    """The walkthrough, in the deck's order: (anchor, title, body)."""
    team = tt(FORGEJO_TEAM) if team_configured() else "the agents' team"
    org = escape(FORGEJO_DREAMS_ORG)
    dream_id, bedtime_md = sample_dream()
    earlier = dreams.dream_id(datetime(2026, 12, 30, 22, 40, 12, tzinfo=timezone.utc))
    readme_rule = (re.search(r"\*\*(.+?)\*\*", DREAMS_README) or [None, ""])[1]
    s = []

    s.append(("picture", "The idea in one picture",
              '<p class="big">The agent works. Afterwards, its day is <em>replayed and written down</em> where it can '
              "read it.</p>"
              + flow([("Agent", "works tickets", "model calls, tools, git", False),
                      ("The record", "MLflow traces", "+ Multica, Forgejo, home", False),
                      ("Bedtime", "stop, snapshot", "static files, no logins", True),
                      ("Dreamers", "run in parallel", "one text file each", True),
                      ("Rookery", "commits", "after checks", True),
                      ("Mount", "<code>/dreams</code>", "read-only", False)])
              + '<p class="note">↺ the agent can read what it dreamt, but nothing uses it yet</p>'
              + '<div class="cols three">'
              '<p><b>Capture only.</b> Today a dream produces files and nothing else. Nothing is injected into the '
              "agent's prompts; it is not told to read them.</p>"
              "<p><b>Per agent.</b> Each agent has its own dreams, its own Dreamers turned on, its own window of time "
              "and its own schedule.</p>"
              "<p><b>Plain parts.</b> Docker containers, a git repository, a read-only mount. No new service: the "
              "Rookery runs it all.</p></div>"))

    words = [
        ("Dream", "One pass for one agent: bedtime, then every Dreamer turned on for it, then one commit. Started by "
                  "<b>Dream now</b>, <code>POST /agents/{name}/dream</code>, or the agent's schedule.", "the Rookery"),
        ("Bedtime", "The routine that puts the agent down safely, takes the snapshot, runs the Dreamers and records "
                    "the dream. One list of steps (<code>BEDTIME</code> in <code>app.py</code>): "
                    + tts(t for t, _ in BEDTIME) + ".", "the Rookery"),
        ("Snapshot", "Static files about the agent's window of time: its MLflow traces first, then Multica, Forgejo "
                     "and a listing of its home. No logins, no live handles. On a volume of its own, "
                     f"{tt(PREFIX + '-<name>-snapshot')}, that no agent mounts; deleted when the dream ends.",
         "the Rookery; read-only to Dreamers"),
        ("Dreamer", "A folder with a <code>compose.yaml</code>. Reads the snapshot, writes one text file. Code, a "
                    "classifier or a model: the process doesn't care.", "whoever wrote it; turned on per agent"),
        ("<code>/dreams</code>", f"The result: a repository per agent, <code>{org}/&lt;name&gt;</code> in Forgejo, "
                                 "copied read-only into its container at <code>/dreams</code>, one folder per dream.",
         "written by the Rookery only"),
    ]
    s.append(("words", "Five words",
              "<p>Everything on this page is one of these.</p><table><tr><th>Word</th><th>What it is</th>"
              "<th>Owned by</th></tr>" + "".join(f"<tr><td>{w}</td><td>{what}</td><td>{who}</td></tr>"
                                                 for w, what, who in words) + "</table>"))

    detail = {
        "start": "<b>Dream now</b> on the agent's page, <code>POST /agents/{name}/dream</code>, or its schedule. One "
                 "dream per agent at a time: while one runs, a second is refused, and so are Start, Restart, Repair "
                 "and Delete (Stop is not).",
        "stop safely": "Waits until the agent has no task, then stops its container. It never interrupts a task: "
                       f"still busy after {deadline_text()}, the dream is skipped. See <a href=\"#bedtime\">Bedtime</a>.",
        "let traces settle": f"Waits {DREAM_SETTLE:g} s (<code>AGENTHOST_DREAM_SETTLE</code>): wuji tags each "
                             "call's trace after the call ends, retrying for about 30 s.",
        "snapshot": "Reads the agent's window from MLflow, then Multica, Forgejo and its home folder, into static "
                    'files on the snapshot volume. See <a href="#snapshot">The snapshot</a>.',
        "dreamers": f"Every Dreamer turned on for this agent runs on that snapshot, at most {DREAMERS_PARALLEL} at "
                    "once (<code>AGENTHOST_DREAMERS_PARALLEL</code>). Each may leave one file, which the Rookery "
                    'checks. See <a href="#gate">The Rookery is the gate</a>.',
        "record the dream": f"<code>bedtime.md</code> and every output that passed: one commit in "
                            f"<code>{org}/&lt;name&gt;</code>, then <code>/dreams</code> is brought up to date while "
                            "the agent still sleeps. This, and only this, moves the window.",
        "wake": "Always, whatever happened: the snapshot is deleted, and the agent is started again if it was running "
                "before, unless you stopped it meanwhile.",
    }
    steps = ["start", *(t for t, _ in BEDTIME), "wake"]
    s.append(("one-dream", "One dream, step by step",
              "<p>A dream, from the button to the file: who does what, in order.</p>" + help_lanes()
              + '<ol>' + "".join(
                  f"<li><b>{escape(t)}.</b> {detail.get(t, escape(t))}</li>" for t in steps) + "</ol>"
              '<p class="muted">A step can skip the dream (a busy agent at the deadline) or fail it (MLflow down, '
              "say). Then nothing is recorded and the window stays where it was; the wake still runs. If the Rookery "
              "itself stops during a dream, that dream is recorded as failed when it starts again.</p>"))

    tz = (f"Daily times here are in {tt(DREAM_TZ_NAME)} (<code>AGENTHOST_DREAM_TZ</code>)."
          + (f' <span class="err-text">{escape(DREAM_TZ_ERROR)}</span>' if DREAM_TZ_ERROR else ""))
    s.append(("bedtime", "Bedtime",
              '<p class="big">Putting the agent down <em>without losing work</em>.</p>'
              "<p>Stopping the agent gives each dream a clean edge: nothing new happens to the agent while it's being "
              "replayed, and nothing in <code>/dreams</code> changes during one of its runs.</p>"
              '<div class="cols"><div class="card lit"><p class="k">Rules</p>' + points([
                  ("Never interrupt a task.", "Wait until the agent is idle, then stop it. Still busy at the deadline, "
                   f"<b>{deadline_text()}</b> (<code>AGENTHOST_DREAM_DEADLINE_MIN</code>)? Skip this dream and record "
                   "why."),
                  ("Busy is what Multica says.", "A task on the agent's runtime that is "
                   + " or ".join(tt(x) for x in CLAIMED) + ", read as the agent's own Multica account, not what "
                   "the container says about itself. If Multica can't say, the agent counts as busy, never idle."),
                  ("No race at the edge.", "Once Multica says idle, the container is paused (frozen, so nothing in it "
                   f"can claim a task), Multica is asked again {DREAM_FREEZE:g} s later, and only then is it "
                   "stopped. A task found then thaws it, and bedtime waits on."),
                  ("Not an operator stop.", "An agent you stopped yourself still dreams (the snapshot doesn't need it "
                   "running) and stays stopped; one that was running is started again."),
                  ("One dream per agent at a time.", "A second request while one runs is refused."),
                  ("Let traces settle.", f"wuji tags each MLflow trace after the call, so wait {DREAM_SETTLE:g} s."),
              ]) + '</div><div class="card"><p class="k">The window</p>' + help_window_svg() + points([
                  ("<code>from</code>", "is the previous recorded dream's <code>to</code>. An agent's first dream "
                   f"starts {DREAM_FIRST_HOURS:g} h before it (<code>AGENTHOST_DREAM_FIRST_HOURS</code>)."),
                  ("<code>to</code>", "is the moment the agent stopped (or bedtime began, if it wasn't running)."),
                  ("Only a recorded dream moves it.", "A skipped or failed dream leaves it, so the next one covers "
                   "the gap."),
              ]) + "</div></div>"
              '<div class="card wide"><p class="k">On a schedule</p>' + points([
                  ("Every N hours", f"(1 to {DREAM_EVERY_MAX_HOURS}), counted from when you save it, or "
                   "<b>daily at</b> a time. " + tz),
                  ("The same dream as Dream now.", "The Rookery's own scheduler looks every "
                   f"{DREAM_SCHEDULE_POLL:g} s, so every rule above holds as it is."),
                  ("No catch-up storm.", "A due time that finds a dream running is skipped. After the Rookery was "
                   "down across several due times, it dreams once, not once for each."),
              ]) + "</div>"))

    rows = ['<tr><td><code>bedtime.md</code></td><td>The manifest: the agent, the dream, its window, and what each '
            "source returned (counts, errors, truncation).</td><td>–</td><td>always</td></tr>"]
    for name, _, required in SNAPSHOT_SOURCES:
        path, what = SOURCE_TEXT.get(name, (f"{name}/", ""))
        rows.append(f"<tr><td>{tt(path)}</td><td>{what}</td><td>{escape(source_cap(name))}</td><td>"
                    + ("required: without it the dream fails" if required else
                       "optional: if it fails, <code>bedtime.md</code> says so and the dream carries on")
                    + "</td></tr>")
    s.append(("snapshot", "The snapshot",
              '<p class="big">A Dreamer sees a <em>folder of files</em>, never a login.</p>'
              "<p>Mounted read-only at <code>/snapshot</code> in every Dreamer. Past its cap, a source keeps what "
              "came first and says so.</p>"
              '<div class="scroll"><table><tr><th>In /snapshot</th><th>What</th><th>Cap</th><th>If it fails</th></tr>'
              + "".join(rows) + "</table></div>"
              '<div class="card lit wide"><p class="k">Why it\'s safe to hand out</p>' + points([
                  ("Read with the agent's own credentials,", "with read calls only: its own Multica account, its own "
                   "Forgejo token, its home folder read-only. A Dreamer can never see anything the agent couldn't."),
                  ("Filtered by the verified token.", "Traces are picked by <code>wuji.token</code>, the token wuji "
                   "checked, not by a label the container sends about itself. A model Dreamer's calls carry its own "
                   f"token ({tt(DREAMER_TOKEN_PREFIX + '<name>')}), so they are never in a snapshot."),
                  ("Nothing live inside.", "Fields the Rookery chose, as JSON or text: no tokens, no URLs with keys, "
                   "no sockets. Every credential the Rookery holds for the agent is replaced by "
                   "<code>[REDACTED]</code>, then each source is scanned for them, exactly; one that still holds one "
                   "is left out."),
                  ("Names, not contents.", "The home listing is made while the agent is stopped, by a one-shot "
                   "container with no network and the home volume read-only."),
                  ("Short-lived.", "No agent container mounts it, and it is deleted when the dream ends."),
              ]) + "</div>"))

    compose = (f"# {DREAMERS_DIR}/activity/compose.yaml\n"
               "x-dreamer:\n"
               "  title: Activity\n"
               "  about: Counts what happened in the window\n"
               f"  timeout: {duration_text(DREAMER_TIMEOUT)}"
               f"          # optional: {duration_text(DREAMER_TIMEOUT)} if not given, at most "
               f"{duration_text(DREAMER_MAX_TIMEOUT)}\n"
               "  model: false          # true: it may call a model, through wuji\n"
               "services:\n"
               "  dreamer:              # required: the one that gets /snapshot and /out\n"
               "    build: .            # or image: registry/name:tag\n"
               '    command: ["python", "/app/activity.py"]\n'
               "    environment: {LEVEL: brief}\n"
               "  helper:               # optional, same rules, no /snapshot and no /out\n"
               "    image: example/classifier:1.2\n")
    here = dv["dreamers"]
    listed = ", ".join(f"<b>{escape(x['name'])}</b>" + (" (uses a model)" if x.get("model") else "")
                       + (' <span class="err-text">invalid</span>' if x.get("error") else "") for x in here)
    s.append(("dreamer", "A Dreamer",
              '<p class="big">A folder with a <code>compose.yaml</code>. <em>One file in, one file out.</em></p>'
              f'<div class="cols"><pre class="code">{escape(compose)}</pre><div><table>'
              "<tr><th>Input</th><td><code>/snapshot</code> read-only, plus " + tts(DREAM_ENV) + "</td></tr>"
              "<tr><th>Output</th><td><code>/out/dream.md</code>: one text file, whatever it decides. No file is "
              '"nothing this time".</td></tr>'
              "<tr><th>Network</th><td>Private to its run: its services reach each other and nothing else. "
              "<code>model: true</code> adds wuji, for its <code>dreamer</code> service only, with a token of its "
              "own.</td></tr>"
              "<tr><th>Credentials</th><td>None. A model Dreamer's own wuji token is the only one ever given.</td></tr>"
              "<tr><th>Time limit</th><td>" + escape(duration_text(DREAMER_TIMEOUT)) + " unless "
              "<code>x-dreamer.timeout</code> says otherwise, at most "
              + escape(duration_text(DREAMER_MAX_TIMEOUT)) + ".</td></tr></table></div></div>"
              "<p><b>Adding one needs no change to the Rookery:</b></p><ol>"
              f"<li>Put a folder in the dreamers folder ({tt(DREAMERS_DIR)}, <code>AGENTHOST_DREAMERS_DIR</code>), "
              "named like an agent (lowercase letters, digits and dashes), but not "
              + " or ".join(tt(x) for x in DREAMER_RESERVED) + ".</li>"
              "<li>Give it a <code>compose.yaml</code> like the one above, and whatever its <code>build</code> needs. "
              "Northworld ships its defaults in <code>dreamers/</code>; others can live anywhere and be pointed at "
              "from <code>.env</code>.</li>"
              f'<li>Press <b>Reload dreamers</b> on the <a href="{ROOT}/dreamers">Dreamers</a> page. One that breaks a '
              "rule is listed with the reason and can't be turned on.</li>"
              "<li>Turn it on for an agent on the agent's page. Its container isn't touched.</li>"
              "<li>Its next dream runs it: <b>Dream now</b>, or wait for the schedule.</li></ol>"
              f'<p class="muted">Here, the dreamers folder is {tt(dv["dir"])}, read {escape(dv["read"] or "never")}'
              + (f", and holds {listed}." if here else ", and holds no Dreamer yet.") + "</p>"))

    s.append(("gate", "The Rookery is the gate",
              '<p class="big">It reads the compose file, builds the containers, and <em>checks what comes out</em>.</p>'
              '<div class="cols three"><div class="card lit"><p class="k">1 · Going in</p>' + points([
                  ("Never handed to Docker.", "The Rookery reads the compose file itself, and never runs "
                   "<code>docker compose</code>."),
                  ("Allowed, per service:", tts(SERVICE_KEYS) + "; a <code>build</code> may be a folder or "
                   + tts(BUILD_KEYS) + ", inside the Dreamer's folder."),
                  ("At the top:", tts(COMPOSE_KEYS) + ", with <code>x-dreamer</code> holding "
                   + tts(X_DREAMER_KEYS) + "."),
                  ("Environment is literal.", "No <code>${VAR}</code>; names follow agent env's rules, so nothing "
                   f"named like a credential ({tt(SECRET_NAME.pattern)})."),
                  ("Anything else is refused, by name,", "and the UI shows the key: " + tts(REFUSED_EXAMPLES)
                   + "…, and at the top " + tts(REFUSED_TOP_EXAMPLES) + "."),
              ]) + '</div><div class="card"><p class="k">2 · Running</p>' + points([
                  ("One fixed template", "for every service: uid 1000, no capabilities, "
                   "<code>no-new-privileges</code>, a read-only root filesystem with a small <code>/tmp</code> in "
                   "memory."),
                  ("Limits:", f"{DREAMER_CPUS:g} CPU, {DREAMER_MEMORY_MB} MB of memory and "
                   f"{DREAMER_PIDS_LIMIT} processes per container, and the Dreamer's time limit."),
                  ("A network of its own", "per run, internal: its services find each other by name and reach "
                   "nothing else. No host path is mounted."),
                  ("All at once,", f"at most {DREAMERS_PARALLEL}, on the same snapshot. None sees another's "
                   "output."),
              ]) + '</div><div class="card lit"><p class="k">3 · Coming out</p>' + points([
                  ("Exactly one file,", "<code>/out/dream.md</code>, valid UTF-8 text, at most "
                   f"<b>{DREAMER_OUTPUT_MAX_KB} KB</b> (<code>AGENTHOST_DREAMER_OUTPUT_MAX_KB</code>)."),
                  ("No credential the Rookery issued appears in it,", "nor any Dreamer's wuji token. It issued them "
                   "all, so it checks for exact matches."),
                  ("Then, and only then,", "it is committed."),
              ]) + "</div></div>"
              "<p><b>Each Dreamer ends as one of these,</b> recorded in <code>bedtime.md</code> and on the agent's "
              "page:</p><table>" + "".join(
                  f'<tr><td><span class="s s-{OUTCOME_TEXT.get(o, ("waiting", ""))[0]}">{escape(o)}</span></td>'
                  f"<td>{OUTCOME_TEXT.get(o, ('', ''))[1]}</td></tr>" for o in DREAMER_OUTCOMES) + "</table>"
              "<p><b>The whole dream</b> shows on the agent's page as one of:</p><table>" + "".join(
                  f'<tr><td><span class="s s-{b}">{escape(st)}</span></td><td>{escape(DREAM_OUTCOME_TEXT.get(st, ""))}'
                  "</td></tr>" for st, b in DREAM_BADGES.items()) + "</table>"))

    term = ('<span class="p">richard@container:~$</span> ls /dreams\n'
            f"README.md  {escape(earlier)}  {escape(dream_id)}\n\n"
            f'<span class="p">richard@container:~$</span> ls /dreams/{escape(dream_id)}\n'
            "activity.md  bedtime.md  summary.md\n\n"
            f'<span class="p">richard@container:~$</span> cat /dreams/{escape(dream_id)}/bedtime.md\n'
            f"{escape(bedtime_md)}\n"
            '<span class="p">richard@container:~$</span> sudo touch /dreams/x\n'
            "<span class=\"bad\">touch: cannot touch '/dreams/x': Read-only file system</span>")
    s.append(("agent", "How it shows up for the agent",
              '<p class="big">A read-only folder at <em>/dreams</em>. That\'s all.</p>'
              + points([
                  ("Append-only.", "Each dream adds one folder, named by its window's end in UTC "
                   f"({tt(dream_id)}), in one commit. Files already there never change."),
                  ("Plain text.", "<code>cat</code>, <code>ls</code> and <code>grep</code> work in every harness: "
                   "Claude Code, OpenCode, Codex. No tool or plugin needed."),
                  ("Data, not instructions.", f"The README at the top says so: <i>{escape(readme_rule)}</i> A dream "
                   "reports what happened; it never tells the agent what to do."),
                  ("Kept in step.", "The copy is brought up to date when a dream is recorded, and on every start, "
                   f"restart and Repair; at most {DREAMS_MAX_MB} MB (<code>AGENTHOST_DREAMS_MAX_MB</code>)."),
                  ("Nothing reads it yet.", "The agent isn't briefed to look. Using it is a later, separate step."),
              ]) + f'<pre class="term">{term}</pre>'
              '<p class="muted">The <code>bedtime.md</code> above is made by the same code as a real one; its '
              "numbers are made up, and what a Dreamer writes is up to the Dreamer.</p>"))

    s.append(("writers", "Who can write what",
              '<p class="big">Only the Rookery writes. The agent <em>can\'t</em>, even with sudo.</p>'
              + flow([("Dreamers", "write <code>/out</code> only", "no credentials; checked", False),
                      ("Rookery", "the only writer", "holds <code>FORGEJO_DREAMS_TOKEN</code>", True),
                      ("Forgejo · the record", f"<code>{org}/&lt;agent&gt;</code>", "its own org, no agents in it", False),
                      ("Volume · a copy", tt(PREFIX + "-<agent>-dreams"), "made by a one-shot container", False),
                      ("Agent container", "<code>/dreams</code> (ro)", "reads only; <span class=\"err-text\">git push: "
                       "refused</span>", False)])
              + '<div class="scroll"><table><tr><th>Who</th><th>Dreams repository</th><th>/dreams</th>'
              "<th>Snapshot</th><th>/out</th></tr>"
              "<tr><td>Rookery</td><td>writes, with its own token</td><td>writes the copy</td><td>writes</td>"
              "<td>reads, checks</td></tr>"
              "<tr><td>A Dreamer</td><td>–</td><td>–</td><td>reads only</td><td>writes its own</td></tr>"
              "<tr><td>The agent</td><td>can't see it</td><td>reads only</td><td>never mounted</td><td>–</td></tr>"
              f"<tr><td>Other agents, {team}</td><td>can't see it</td><td>–</td><td>–</td><td>–</td></tr>"
              "</table></div>"
              '<div class="cols three">'
              "<p><b>Not in the agent's namespace.</b> An agent owns its own Forgejo repositories, and its token can "
              "do anything there.</p>"
              f"<p><b>Not in the agents' organisation.</b> {team} can write every repository there. "
              f"<code>{org}</code> is private, with no teams and no agent in it.</p>"
              "<p><b>A real read-only mount.</b> Remounting needs a capability the container doesn't have, so sudo "
              "doesn't help. The dreams token never enters any container.</p></div>"))

    s.append(("left-out", "What's left out on purpose",
              '<p class="big">Deliberately small: what a dream is <em>not, yet</em>.</p>' + points([
                  ("No chaining.", "Dreamers don't read each other's output from the same dream."),
                  ("No automatic use.", "The agent isn't told to read <code>/dreams</code>, and nothing is injected "
                   "into its prompts."),
                  ("No wake routine, no backup.", "Bedtime is a list of steps, so these can be added later."),
                  ("No structure imposed.", "A Dreamer's output is just text. Other things may key off it later."),
                  ("No live access for Dreamers.", "A snapshot, never a login; only a model Dreamer gets a token, "
                   "its own, for wuji."),
              ])))
    return s


@ui.get("/dreaming")
async def how_dreaming_works(req: Request):
    dv = await run_in_threadpool(dreamers_view)
    sections = help_sections(dv)
    state = ("Dreams are <b>on</b> on this AgentHost." if dream_configured() else
             'Dreams are <b>off</b> on this AgentHost: they need <code>MLFLOW_URL</code> and the dreams repository '
             "(<code>FORGEJO_DREAMS_TOKEN</code>).")
    body = ('<div class="help"><p class="lede">The shape of the process: how a dream starts, what runs, who may touch '
            "what, and how the result shows up inside the agent's container. Not what the Dreamers conclude, only "
            f"the machinery around them. {state}</p>"
            '<ol class="toc">' + "".join(f'<li><a href="#{a}">{escape(t)}</a></li>' for a, t, _ in sections) + "</ol>"
            + "".join(f'<h2 id="{a}">{escape(t)}</h2>{b}' for a, t, b in sections)
            + f'<p class="muted">Back to <a href="{ROOT}/dreamers">Dreamers</a> or <a href="{ROOT}/">Agents</a>.</p>'
            "</div>")
    return page("How dreaming works", body, req)


@ui.post("/agents/{name}/dreamers")
async def save_dreamers(req: Request, name: str):
    body = (await req.body())[:200_000].decode(errors="replace")
    on = urllib.parse.parse_qs(body).get("on", [])
    try:
        await run_in_threadpool(ah.set_dreamers, name, ah.DreamersOn(on=on))
    except HTTPException as e:
        return page("Error", f'<p><a href="{ROOT}/agents/{escape(name)}">Back</a></p>', req, problem(e),
                    status=e.status_code)
    except ValidationError as e:
        return page("Error", "", req, problem(e), status=422)
    return go(f"/agents/{name}", "dreamers")


@ui.post("/agents/{name}/schedule")
async def save_schedule(req: Request, name: str):
    f = await form(req)
    kind = f.get("kind", "off")
    try:
        body = Schedule(**({"every_hours": f.get("hours")} if kind == "every" else
                              {"daily_at": f.get("at")} if kind == "daily" else {}))
        await run_in_threadpool(ah.set_schedule, name, body)
    except HTTPException as e:
        return page("Error", f'<p><a href="{ROOT}/agents/{escape(name)}">Back</a></p>', req, problem(e),
                    status=e.status_code)
    except ValidationError as e:
        return page("Error", f'<p><a href="{ROOT}/agents/{escape(name)}">Back</a></p>', req, problem(e), status=422)
    return go(f"/agents/{name}", "schedule")


@ui.get("/agents/{name}/{action}")
async def confirm(req: Request, name: str, action: str):
    if action not in (*ACTIONS, "delete") or name not in state:
        return page("Not found", "", req, "No such agent or action.", status=404)
    n = escape(name)
    if action == "repair":
        extra = ("<p>Checks each setup step again (container and credentials, including its SSH key on Forgejo, "
                 "Forgejo team, Multica agent, dreams repository and its copy at /dreams) and redoes any that is "
                 "missing. Nothing that exists is changed: "
                 "its SSH key is kept and registered once.</p>")
    elif action == "dream":
        extra = (f"<p>Bedtime waits until the agent has no task running (never interrupting one: if it is still "
                 f"busy after {DREAM_DEADLINE / 60:g} min, this dream is skipped), stops it, takes a snapshot of "
                 "its model calls since its last dream from MLflow, and records the dream as "
                 f"<code>&lt;time&gt;/bedtime.md</code> in <code>{escape(dreams_repo_name(name))}</code> and at "
                 "<code>/dreams</code>. Then it starts the agent again, unless you had stopped it. This takes a few "
                 "minutes.</p>")
    else:
        extra = ('<p>This removes the container <b>and its home volume</b> (SSH key, Multica login, anything not '
                 'pushed) and its copy of its dreams, archives its dreams repository, and revokes everything it '
                 'could still reach Git and models with: its Forgejo user\'s '
                 'tokens and SSH keys (and that user can no longer sign in), and its wuji and Multica tokens. '
                 'If one of them can\'t be revoked, the agent is kept until a later Delete finishes. The Forgejo '
                 'user and the Multica account are kept for their history, and so is its Multica agent.</p>'
                 '<label>Type the agent name to confirm '
                 f'<input name="confirm" required autocomplete="off" pattern="{n}"></label>'
                 if action == "delete" else "")
    body = (f'<form method="post" action="{ROOT}/agents/{n}/{action}" class="card">'
            f"<p>{escape(action.capitalize())} <b>{n}</b>?</p>{extra}"
            f'<button class="{"danger" if action == "delete" else ""}">{escape(action.capitalize())}</button> '
            f'<a href="{ROOT}/agents/{n}">Cancel</a></form>')
    return page(f"{action.capitalize()} {name}", body, req)


@ui.post("/agents/{name}/{action}")
async def act(req: Request, name: str, action: str):
    f = await form(req)
    try:
        if action == "delete":
            if f.get("confirm") != name:
                return page(f"Delete {name}", "", req, "Name did not match; nothing was deleted.", status=422)
            await run_in_threadpool(ah.delete_agent, name)
            return go("/", "delete")
        if action not in ACTIONS:
            raise HTTPException(404, "no such action")
        await run_in_threadpool(ACTIONS[action], name)
    except HTTPException as e:
        if e.status_code == 502:  # recorded as last_error on the agent page
            return go(f"/agents/{name}")
        return page("Error", f'<p><a href="{ROOT}/">Back</a></p>', req, problem(e), status=e.status_code)
    return go(f"/agents/{name}", action)


@ui.get("/images/rebuild")
def rebuild_confirm(req: Request):
    body = (f'<form method="post" action="{ROOT}/images/rebuild" class="card"><p>Rebuild the agent image with the '
            'latest Claude Code, Codex, OpenCode and Multica? This takes a few minutes. Each agent moves to the new '
            'image on its next start or restart (its root filesystem is reset; its home is kept).</p>'
            f'<button>Rebuild</button> <a href="{ROOT}/">Cancel</a></form>')
    return page("Rebuild image", body, req)


@ui.post("/images/rebuild")
async def rebuild(req: Request):
    try:
        await run_in_threadpool(ah.rebuild_image)
    except Exception as e:  # noqa: BLE001 - shown to the operator, nothing secret in a build error
        return page("Rebuild failed", "", req, problem(e), status=502)
    return go("/", "rebuild")
