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
import time
import urllib.parse
from html import escape
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from pydantic import ValidationError

from agenthost import app as ah

ROOT = "/ui"
COOKIE = "agenthost_session"
SESSION_SECONDS = 8 * 3600
ASSETS = Path(__file__).parent / "ui"  # style.css, favicon.svg, fonts/: Northworld's look
FONTS = ("ibm-plex-sans.woff2", "ibm-plex-mono-400.woff2", "ibm-plex-mono-500.woff2", "ibm-plex-mono-600.woff2")
PUBLIC = ("/login", "/style.css", "/favicon.svg", *(f"/fonts/{f}" for f in FONTS))  # the login page needs them, signed out
MARK = ('<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="5"/>'
        '<path d="M12 0v6M12 18v6M0 12h6M18 12h6"/></svg>')
KEY = hashlib.sha256(b"agenthost-ui-session:" + ah.TOKEN.encode()).digest()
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
STEP_TITLES = {"rookery": "Container and credentials", "forgejo_team": "Forgejo team", "multica_agent": "Multica agent",
               "dreams": "Dreams repository"}

ui = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


# --- Session -----------------------------------------------------------------
def sign(expires: int) -> str:
    return f"{expires}.{hmac.new(KEY, str(expires).encode(), hashlib.sha256).hexdigest()}"


def by_bearer(req: Request) -> bool:
    """The API's credential, sent by a proxy that signs its user in. Browsers never send it
    on their own, and another site can't make them (it would need CORS, which this app has none of)."""
    return hmac.compare_digest(req.headers.get("authorization", "").encode(), f"Bearer {ah.TOKEN}".encode())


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
        + (f'<a class="mark" href="{escape(ah.HOME_URL)}">{MARK}Northworld</a><span class="crumb">/</span>'
           f'<a class="app" href="{ROOT}/">AgentHost</a>' if ah.HOME_URL else  # back to the stack's home page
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
    extra = {"forgejo_team": ah.FORGEJO_TEAM, "multica_agent": v.get("multica_agent") or "",
             "dreams": ah.dreams_repo_name(v["name"])}.get(step, "")
    return escape(STEP_TITLES[step] + (f" {extra}" if extra else ""))


def setup_plan() -> str:
    """What adding an agent does, here: the steps this AgentHost is configured for."""
    team = (f"Its Forgejo user joins the team <code>{escape(ah.FORGEJO_TEAM)}</code>, so it can work in "
            "that team's repositories." if ah.team_configured() else
            "Forgejo team: off (<code>FORGEJO_TEAM</code> not set). Give its Forgejo user access yourself.")
    mul = ("It is registered in Multica: an agent of the same name in the workspace "
           f"<code>{escape(ah.MULTICA_WORKSPACE)}</code>, on its own runtime, with the harness and model you "
           "choose below, ready to be assigned issues. Its daemon signs in with its own runtime account "
           "(a plain member of that workspace), not with AgentHost's token, and that account creates the "
           "agent: the runtime is its own and stays private. This finishes a minute or two "
           "after the container starts." if ah.multica_configured() else
           "Multica agent: off (<code>MULTICA_WORKSPACE</code> not set). No agent gets a Multica daemon: "
           "AgentHost's own token never enters an agent container.")
    dreams = (f"Its dreams repository <code>{escape(ah.FORGEJO_DREAMS_ORG)}/&lt;name&gt;</code> in Forgejo, which "
              "only AgentHost can write to, and a read-only copy of it in the container at <code>/dreams</code>."
              if ah.dreams_configured() else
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
                "dreams repository (<code>FORGEJO_DREAMS_TOKEN</code>).</p>")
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
    rows.append(("Next window starts", escape(d["next_from"] or f"{ah.DREAM_FIRST_HOURS:g} h before its first dream")))
    rows += schedule_rows(d["schedule"])
    button = ('<p class="muted">Dreaming: Start, Restart, Repair and Delete wait until it is over.</p>'
              if d["running"] else f'<p><a class="btn" href="{ROOT}/agents/{n}/dream">Dream now</a></p>')
    return ("<h2>Dreams</h2><table>" + "".join(f"<tr><th>{k}</th><td>{val}</td></tr>" for k, val in rows)
            + "</table>" + button + schedule_form(v) + dreamers_form(v))


def local_time(t: str) -> str:
    """A UTC time as the agent page shows it: UTC, and in AGENTHOST_DREAM_TZ when that isn't UTC."""
    if ah.DREAM_TZ_NAME == "UTC":
        return t
    return f"{t} ({ah.parse_utc(t).astimezone(ah.DREAM_TZ).strftime('%Y-%m-%d %H:%M')} {ah.DREAM_TZ_NAME})"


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
            f'max="{ah.DREAM_EVERY_MAX_HOURS}" value="{sch.get("every_hours") or 24}"> hours, from when you save</label>'
            f'<label class="check">{radio("daily")} Daily at <input type="time" name="at" '
            f'value="{escape(sch.get("daily_at") or "03:00")}"> {escape(ah.DREAM_TZ_NAME)}</label>'
            + (f'<p class="err">{escape(ah.DREAM_TZ_ERROR)}</p>' if ah.DREAM_TZ_ERROR else "")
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
        return (f'<p class="muted">No Dreamers in <code>{escape(str(ah.DREAMERS_DIR))}</code>: a dream records only '
                f'its <code>bedtime.md</code>. See <a href="{ROOT}/dreamers">Dreamers</a>.</p>')
    return (f'<form method="post" action="{ROOT}/agents/{n}/dreamers" class="card">'
            '<p><b>Dreamers</b></p><p class="muted">Each Dreamer turned on reads this agent\'s snapshot in its next dreams and writes one '
            'file next to <code>bedtime.md</code>. Changing this doesn\'t touch its container.</p>'
            + "".join(boxes) + '<button>Save Dreamers</button></form>')


def harness_label(v: dict) -> str:
    h = ah.HARNESSES.get(v.get("harness") or "", {})
    return escape(f'{h.get("title", v.get("harness") or "–")} · {v.get("model") or "–"}')


def harness_fields(v: dict) -> str:
    """Harness (every one in ah.HARNESSES; those this AgentHost can't run are disabled) and model."""
    chosen = v.get("harness") or ah.default_harness()
    opts = "".join(
        f'<option value="{escape(k)}"{" selected" if k == chosen else ""}{"" if h["ready"]() else " disabled"}>'
        f'{escape(h["title"])}{"" if h["ready"]() else " (needs " + escape(h["needs"]) + ")"}</option>'
        for k, h in ah.HARNESSES.items())
    defaults = ", ".join(f'<code>{escape(h["model"])}</code> for {escape(h["title"])}' for h in ah.HARNESSES.values())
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
    return Response((ASSETS / "style.css").read_text(), media_type="text/css")


@ui.get("/favicon.svg")
def favicon():
    return Response((ASSETS / "favicon.svg").read_text(), media_type="image/svg+xml")


@ui.get("/fonts/{name}")
def font(name: str):
    if name not in FONTS:  # only these files, never a path
        raise HTTPException(404)
    return Response((ASSETS / "fonts" / name).read_bytes(), media_type="font/woff2")


@ui.get("/login")
def login_page(req: Request, error: str | None = None):
    return page("Log in", f'<form method="post" action="{ROOT}/login" class="card">'
                          '<label>Token <input type="password" name="token" autofocus required '
                          'autocomplete="current-password"></label><button>Log in</button></form>',
                req, error, status=401 if error else 200)


@ui.post("/login")
async def login(req: Request):
    if not hmac.compare_digest((await form(req)).get("token", "").encode(), ah.TOKEN.encode()):
        ah.audit("ui-login-failed", None, "bad token")
        return login_page(req, "Wrong token.")
    ah.audit("ui-login", None)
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
    body = (f'<p class="muted">{len(agents)} of {ah.MAX_AGENTS} agents · {used_cpu:g} of {ah.TOTAL_CPUS:g} CPUs · '
            f'{used_mem} of {ah.TOTAL_MEMORY_MB} MB reserved. Refreshes every 10 s.</p>'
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
    wuji_note = ("" if ah.wuji_configured() else
                 '<p class="err">wuji is not configured on this AgentHost: set <code>WUJI_URL</code> and '
                 '<code>WUJI_ADMIN_TOKEN</code> in its <code>.env</code>. Agents cannot start without it.</p>')
    body = (wuji_note + setup_plan() + f'<form method="post" action="{ROOT}/new" class="card">'
            f'<label>Name <input name="name" value="{escape(v["name"])}" required pattern="[a-z0-9][a-z0-9\\-]{{0,30}}">'
            '<small>Lowercase letters, digits and dashes. Also names its Forgejo user.</small></label>'
            f'<label>CPUs <input name="cpus" type="number" step="0.25" min="0.25" max="{ah.MAX_CPUS:g}" '
            f'value="{escape(v["cpus"])}" required><small>Max {ah.MAX_CPUS:g} per agent.</small></label>'
            f'<label>Memory (MB) <input name="memory_mb" type="number" step="256" min="256" max="{ah.MAX_MEMORY_MB}" '
            f'value="{escape(v["memory_mb"])}" required><small>Max {ah.MAX_MEMORY_MB} per agent.</small></label>'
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
        if bad := [k for k in env if ah.SECRET_NAME.search(k)]:
            raise ValueError(f"Environment: {bad[0]} looks like a credential. Put this under Credentials: "
                             "Environment is shown on the agent page.")
        spec = ah.Spec(name=f.get("name", ""), cpus=f.get("cpus", ""), memory_mb=f.get("memory_mb", ""),
                       harness=f.get("harness") or None, model=f.get("model", "").strip() or None,
                       env=env, secrets=parse_kv(f.get("secrets", ""), "Credentials"))
        await run_in_threadpool(ah.create_agent, spec)
    except HTTPException as e:
        if e.status_code == 502 and f.get("name") in ah.state:  # kept, with last_error: show it there
            return go(f"/agents/{f['name']}")
        return new_page(req, redisplay(f), problem(e))
    except (ValidationError, ValueError) as e:
        return new_page(req, redisplay(f), problem(e))
    return go(f"/agents/{spec.name}", "created")


def redisplay(f: dict) -> dict:
    """Form values safe to send back with an error: no credential fields, and no Environment line whose
    name looks secret (the guard above refuses those, so they'd otherwise be echoed right back)."""
    env = "\n".join(line for line in f.get("env", "").splitlines()
                    if not ah.SECRET_NAME.search(line.partition("=")[0].strip()))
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
    limit = "–" if x["error"] else escape(ah.duration_text(x["timeout"]))
    return (f'<tr><td><b>{escape(x["name"])}</b><br><small>{escape(x["title"] or "")}</small></td><td>{state}</td>'
            f'<td>{limit}</td><td>{services}</td><td>{escape(", ".join(x["on_for"])) or "–"}</td></tr>')


@ui.get("/dreamers")
async def dreamers_page(req: Request):
    r = await run_in_threadpool(ah.dreamers_view)
    rows = "".join(dreamer_row(x) for x in r["dreamers"])
    body = (f'<p class="muted">Dreamers are folders in <code>{escape(r["dir"])}</code> '
            "(<code>AGENTHOST_DREAMERS_DIR</code>), each with a <code>compose.yaml</code>. They were read "
            f'{escape(r["read"] or "never")}; add, change or remove a folder, then press Reload dreamers. '
            "Turn them on for an agent on its page.</p>"
            + (f'<p class="err">{escape(r["error"])}</p>' if r["error"] else "")
            + '<table><tr><th>Dreamer</th><th>State</th><th>Time limit</th><th>Services</th><th>On for</th></tr>'
            + (rows or '<tr><td colspan="5" class="muted">No Dreamers in the folder.</td></tr>') + "</table>"
            + "".join(f'<p class="err">{escape(u["dreamer"])} is gone from the folder, but its wuji token '
                      f'<code>{escape(u["name"])}</code> is not revoked yet: {escape(u["trouble"] or "")} '
                      "Reload tries again.</p>" for u in r["unrevoked"])
            + f'<form method="post" action="{ROOT}/dreamers/reload"><button>Reload dreamers</button></form>'
            '<p class="muted">The Rookery reads each compose file itself and never hands it to Docker. A service may '
            "only have <code>" + "</code>, <code>".join(ah.SERVICE_KEYS) + "</code>; anything else is refused, and "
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
        body = ah.Schedule(**({"every_hours": f.get("hours")} if kind == "every" else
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
    if action not in (*ACTIONS, "delete") or name not in ah.state:
        return page("Not found", "", req, "No such agent or action.", status=404)
    n = escape(name)
    if action == "repair":
        extra = ("<p>Checks each setup step again (container and credentials, including its SSH key on Forgejo, "
                 "Forgejo team, Multica agent, dreams repository and its copy at /dreams) and redoes any that is "
                 "missing. Nothing that exists is changed: "
                 "its SSH key is kept and registered once.</p>")
    elif action == "dream":
        extra = (f"<p>Bedtime waits until the agent has no task running (never interrupting one: if it is still "
                 f"busy after {ah.DREAM_DEADLINE / 60:g} min, this dream is skipped), stops it, takes a snapshot of "
                 "its model calls since its last dream from MLflow, and records the dream as "
                 f"<code>&lt;time&gt;/bedtime.md</code> in <code>{escape(ah.dreams_repo_name(name))}</code> and at "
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
