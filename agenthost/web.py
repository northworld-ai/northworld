"""Browser UI for AgentHost, mounted at /ui.

No JavaScript and no templates engine: every page is built below with html.escape.
Every action calls the same functions as the JSON API in app.py, so the UI
can't do anything the API can't, and every mutation is audited the same way.

Auth: the login form takes AGENTHOST_TOKEN and sets a signed, expiring session
cookie (HttpOnly, SameSite=Strict, and Secure when served over HTTPS). POSTs from
another origin are refused.
"""
import hashlib
import hmac
import time
import urllib.parse
from html import escape

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from pydantic import ValidationError

from agenthost import app as ah

ROOT = "/ui"
COOKIE = "agenthost_session"
SESSION_SECONDS = 8 * 3600
KEY = hashlib.sha256(b"agenthost-ui-session:" + ah.TOKEN.encode()).digest()
ACTIONS = {"start": ah.start_agent, "stop": ah.stop_agent, "restart": ah.restart_agent}
OK = {"created": "Agent created.", "start": "Agent started.", "stop": "Agent stopped.",
      "restart": "Agent restarted.", "delete": "Agent deleted.", "rebuild": "Image rebuilt.",
      "wuji": "Wuji updated."}

ui = FastAPI()


def sign(expires: int) -> str:
    msg = expires.to_bytes(8, "big")
    return hmac.new(KEY, msg, hashlib.sha256).hexdigest()[:16]


def logged_in(req: Request) -> bool:
    try:
        s = urllib.parse.unquote(req.cookies.get(COOKIE, ""))
        expires, sig = s.rsplit(":", 1)
        return int(expires) > time.time() and hmac.compare_digest(sign(int(expires)), sig)
    except (ValueError, KeyError):
        return False


async def guard(req: Request, call_next):
    if req.method == "POST" and (not logged_in(req) or req.headers.get("origin") not in (None, str(req.base_url)[:-1])):
        return PlainTextResponse("Unauthorized", status_code=403)
    return await call_next(req)


ui.middleware("http")(guard)


async def form(req: Request) -> dict[str, str]:
    """Parse application/x-www-form-urlencoded. Empty values are kept (checkbox unchecked)."""
    return dict((await req.form()).multi_items())


def go(path: str, ok: str | None = None) -> RedirectResponse:
    dest = f"{ROOT}{path}"
    if ok:
        dest += f"?ok={ok}"
    return RedirectResponse(dest, status_code=303)


def problem(e: Exception) -> str:
    if isinstance(e, ValidationError):
        return "; ".join(f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in e.errors())
    return str(e)


def page(title: str, body: str, req: Request | None = None, error: str | None = None,
         refresh: str | None = None, status: int = 200) -> HTMLResponse:
    nav = (f'<nav><a href="{ROOT}/">Agents</a> <form method="post" action="{ROOT}/logout" class="inline">'
           f'<button>Logout</button></form></nav>' if req and logged_in(req) else "")
    flash = f'<div class="ok">{escape(OK.get(error, "Done."))}</div>' if error and error in OK else ""
    err = f'<div class="err">{escape(error)}</div>' if error and error not in OK else ""
    meta = f'<meta http-equiv="refresh" content="10;url={ROOT}{refresh}">' if refresh else ""
    return HTMLResponse(f'<!DOCTYPE html><html><head><meta charset="utf-8"><title>{escape(title)} – AgentHost</title>'
                        f'<style>{CSS}</style>{meta}</head><body><header><b>AgentHost</b>{nav}</header>'
                        f'<main>{flash}{err}{body}</main></body></html>', status=status)


def badge(status: str) -> str:
    return f'<span class="s s-{status}">{status}</span>'


def usage(v: dict) -> tuple[str, str]:
    u = v.get("usage")
    return (f"{u['cpu_percent']:.0f}%" if u else "–", f"{u['memory_mb']:.0f} MB" if u else "–")


def buttons(name: str, status: str) -> str:
    return " ".join(f'<a class="btn" href="{ROOT}/agents/{escape(name)}/{a}">{a.capitalize()}</a>' for a in ACTIONS)


def kv_lines(d: dict) -> str:
    return "\n".join(f"{k}={v}" for k, v in d.items())


@ui.get("/")
async def inventory(req: Request):
    if not logged_in(req):
        return login_page(req)
    agents = await run_in_threadpool(ah.list_agents)
    rows = "".join(
        f'<tr><td><a href="{ROOT}/agents/{escape(v["name"])}">{escape(v["name"])}</a></td>'
        f'<td>{badge(v["status"])}</td><td>{v["cpus"]}g</td><td>{v["memory_mb"]} MB</td>'
        f'<td>{escape(v.get("forgejo_user") or "–")}</td><td>{buttons(v["name"], v["status"])}</td></tr>'
        for v in agents)
    used_cpu = sum(v["cpus"] for v in agents)
    used_mem = sum(v["memory_mb"] for v in agents)
    body = (f'<p class="muted">{len(agents)} of {ah.MAX_AGENTS} agents · {used_cpu:g} of {ah.TOTAL_CPUS:g} CPUs · '
            f'{used_mem} of {ah.TOTAL_MEMORY_MB} MB reserved. Refreshes every 10 s.</p>'
            '<table><tr><th>Name</th><th>Status</th><th>CPU</th><th>Memory</th><th>Forgejo user</th><th></th></tr>'
            + (rows or '<tr><td colspan="6" class="muted">No agents yet.</td></tr>') + "</table>"
            f'<p><a class="btn" href="{ROOT}/new">New agent</a> '
            f'<a class="btn" href="{ROOT}/images/rebuild">Rebuild image</a></p>')
    return page("Agents", body, req, refresh="/")


@ui.get("/new")
def new_page(req: Request, values: dict | None = None, error: str | None = None):
    v = {"name": "", "cpus": "1", "memory_mb": "2048", "env": "", **(values or {})}
    body = (f'<form method="post" action="{ROOT}/new" class="card">'
            f'<label>Name <input name="name" value="{escape(v["name"])}" required pattern="[a-z0-9][a-z0-9\\-]{{0,30}}">'
            '<small>Lowercase letters, digits and dashes. Also names its Forgejo user.</small></label>'
            f'<label>CPUs <input name="cpus" type="number" step="0.25" min="0.25" max="{ah.MAX_CPUS:g}" '
            f'value="{escape(v["cpus"])}" required><small>Max {ah.MAX_CPUS:g} per agent.</small></label>'
            f'<label>Memory (MB) <input name="memory_mb" type="number" step="256" min="256" max="{ah.MAX_MEMORY_MB}" '
            f'value="{escape(v["memory_mb"])}" required><small>Max {ah.MAX_MEMORY_MB} per agent.</small></label>'
            '<label>Environment <textarea name="env" rows="3" placeholder="FOO=bar">'
            f'{escape(v.get("env", ""))}</textarea><small>One NAME=value per line. '
            'Shown on the agent page, so no credentials here.</small></label>'
            '<button>Create and start</button></form>')
    return page("New agent", body, req, error, status=422 if error else 200)


@ui.post("/new")
async def create(req: Request):
    f = await form(req)
    try:
        spec = ah.Spec(name=f.get("name", ""), cpus=f.get("cpus", ""), memory_mb=f.get("memory_mb", ""),
                       env=ah.parse_kv(f.get("env", ""), "Environment"))
        await run_in_threadpool(ah.create_agent, spec)
    except HTTPException as e:
        if e.status_code == 502 and f.get("name") in ah.state:
            return go(f"/agents/{f['name']}")
        return new_page(req, f, problem(e))
    except (ValidationError, ValueError) as e:
        return new_page(req, f, problem(e))
    return go(f"/agents/{spec.name}", "created")


@ui.get("/agents/{name}")
async def detail(req: Request, name: str):
    try:
        v = await run_in_threadpool(ah.get_agent, name)
    except HTTPException as e:
        return page("Not found", "", req, problem(e), status=e.status_code)
    cpu, mem = usage(v)
    rows = [("Status", badge(v["status"])), ("CPU", cpu), ("Memory", mem),
            ("Forgejo user", escape(v.get("forgejo_user") or "–")),
            ("Environment", f'<pre>{escape(kv_lines(v["env"])) or "–"}</pre>'),
            ("Credentials", escape(", ".join(v["secrets"])) or "–")]
    err = (f'<div class="err"><b>Last error</b><pre>{escape(v["last_error"])}</pre>'
           'Fix the cause (e.g. capacity, Forgejo, image build), then start the agent again.</div>'
           if v["last_error"] else "")
    body = (err + "<table>" + "".join(f"<tr><th>{k}</th><td>{val}</td></tr>" for k, val in rows) + "</table>"
            f"<p>{buttons(name, v['status'])}</p>")
    return page(name, body, req, refresh=f"/agents/{name}")


@ui.get("/agents/{name}/{action}")
async def confirm(req: Request, name: str, action: str):
    if action not in (*ACTIONS, "delete") or name not in ah.state:
        return page("Not found", "", req, "No such agent or action.", status=404)
    n = escape(name)
    extra = ('<p>This removes the container <b>and its home volume</b> (SSH key, Multica login, anything not '
             'pushed). The Forgejo user is kept.</p><label>Type the agent name to confirm '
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
        if e.status_code == 502:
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
    except Exception as e:
        return page("Rebuild failed", "", req, problem(e), status=502)
    return go("/", "rebuild")


# --- Login / Logout --------------------------------------------------------
def login_page(req: Request, error: str | None = None) -> HTMLResponse:
    body = (f'<form method="post" action="{ROOT}/login" class="card">'
            f'<label>Token <input name="token" type="password" required autocomplete="off"></label>'
            f'<button>Log in</button></form>')
    return page("Log in", body, req, error)


@ui.post("/login")
async def login(req: Request):
    token = (await form(req)).get("token", "")
    if not hmac.compare_digest(token.encode(), ah.TOKEN.encode()):
        return login_page(req, "Wrong token.")
    expires = int(time.time()) + SESSION_SECONDS
    sig = sign(expires)
    resp = go("/")
    resp.set_cookie(COOKIE, f"{expires}:{sig}", max_age=SESSION_SECONDS, httponly=True, samesite="strict",
                    secure=req.url.scheme == "https")
    return resp


@ui.post("/logout")
def logout(req: Request):
    resp = go("/")
    resp.delete_cookie(COOKIE)
    return resp


CSS = """
body{font:15px/1.45 system-ui,sans-serif;margin:0;color:#1d1d1f;background:#f6f6f4}
header{display:flex;gap:1.5rem;align-items:center;padding:.6rem 1.5rem;background:#1d1d1f;color:#fff}
nav{display:flex;gap:1rem;align-items:center;flex:1}nav a{color:#ddd}nav form{margin-left:auto}
main{max-width:960px;margin:1.5rem auto;padding:0 1.5rem}h1{font-size:1.4rem}
table{border-collapse:collapse;width:100%;background:#fff}th,td{text-align:left;padding:.45rem .7rem;
border-bottom:1px solid #e4e4e0;vertical-align:top}th{font-weight:600;color:#555}
pre{margin:0;white-space:pre-wrap;word-break:break-all;font-size:13px}
.err{background:#f6d2cf;padding:.6rem 1rem;margin-bottom:1rem;border-left:3px solid #c41}
.ok{background:#cdeccb;padding:.6rem 1rem;margin-bottom:1rem;border-left:3px solid #2a4}
.muted{color:#666}.s{padding:.05rem .45rem;border-radius:3px;background:#ddd;font-size:13px}
.btn{display:inline-block;padding:.35rem .7rem;background:#1d1d1f;color:#fff;text-decoration:none;
border:none;border-radius:3px;cursor:pointer;font-size:14px}
button:not(.inline){display:inline-block;padding:.35rem .7rem;background:#1d1d1f;color:#fff;
border:none;border-radius:3px;cursor:pointer;font-size:14px}
.danger{background:#c41}.inline{display:inline}
card{background:#fff;padding:1.2rem 1.5rem;border-radius:6px;box-shadow:0 1px 3px rgba(0,0,0,.08)}
label{display:block;margin:.8rem 0}label input,label textarea,label select{width:100%;padding:.35rem .5rem;
font-size:14px;border:1px solid #ccc;border-radius:3px;box-sizing:border-box}
small{display:block;color:#555;font-size:13px;margin-top:.15rem}
input[type=radio]{position:absolute;opacity:0;width:auto}
.tab{display:inline-block;margin:.4rem .3rem .6rem 0;padding:.25rem .7rem;border:1px solid #888;border-radius:3px;
font-weight:400;cursor:pointer}input[type=radio]:checked+.tab{background:#1d1d1f;color:#fff;border-color:#1d1d1f}
input[type=radio]:focus-visible+.tab{outline:2px solid #4a7fd6}
.s-running{background:#cdeccb}.s-exited,.s-missing,.s-dead{background:#f6d2cf}.s-restarting{background:#fbe8b5}
"""
