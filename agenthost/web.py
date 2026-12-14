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
import re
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
      "restart": "Agent restarted.", "delete": "Agent deleted.", "rebuild": "Image rebuilt."}

ui = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


# --- Session -----------------------------------------------------------------
def sign(expires: int) -> str:
    return f"{expires}.{hmac.new(KEY, str(expires).encode(), hashlib.sha256).hexdigest()}"


def logged_in(req: Request) -> bool:
    expires, _, _ = req.cookies.get(COOKIE, "").partition(".")
    return expires.isdigit() and int(expires) > time.time() and \
        hmac.compare_digest(req.cookies[COOKIE], sign(int(expires)))


@ui.middleware("http")
async def guard(req: Request, call_next):
    if req.method == "POST":  # SameSite=Strict already blocks cross-site cookies; this is belt and braces
        origin = req.headers.get("origin")
        if origin and urllib.parse.urlsplit(origin).netloc != req.headers.get("host"):
            return PlainTextResponse("cross-origin request refused", 403)
    if req.url.path.removeprefix(ROOT) not in ("/login", "/style.css") and not logged_in(req):
        return RedirectResponse(f"{ROOT}/login", 303)
    resp = await call_next(req)
    resp.headers.update({"Content-Security-Policy": "default-src 'none'; style-src 'self'; form-action 'self'; "
                                                    "frame-ancestors 'none'; base-uri 'none'",
                         # Not no-referrer: with it, browsers send `Origin: null` on our own forms.
                         "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin",
                         "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})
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
    nav = (f'<nav><a href="{ROOT}/">Agents</a> <a href="{ROOT}/new">New agent</a>'
           f'<form method="post" action="{ROOT}/logout"><button>Log out</button></form></nav>'
           if req and logged_in(req) else "")
    return HTMLResponse(
        f'<!doctype html><html><head><meta charset="utf-8"><title>{escape(title)} · AgentHost</title>'
        f'<meta name="viewport" content="width=device-width">'
        + (f'<meta http-equiv="refresh" content="10;url={ROOT}{escape(refresh)}">' if refresh else "")
        + f'<link rel="stylesheet" href="{ROOT}/style.css"></head><body><header><b>AgentHost</b>{nav}</header><main>'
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


def buttons(name: str, status: str) -> str:
    acts = ["stop", "restart"] if status == "running" else ["start"]
    n = escape(name)
    return " ".join(f'<a class="btn" href="{ROOT}/agents/{n}/{a}">{a}</a>' for a in [*acts, "delete"])


def kv_lines(d: dict) -> str:
    return "\n".join(f"{k}={v}" for k, v in d.items())


# --- Provider presets ----------------------------------------------------------
# A preset turns one pasted key into the env/secrets each CLI in the image reads. It is a UI
# convenience: the result is an ordinary Spec. Values verified against docs.ollama.com and models.dev
# (2026-12); see README "Model providers".
OLLAMA_URL = "https://ollama.com"  # Claude Code appends /v1/messages itself
OLLAMA_MODEL_VARS = ("ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
                     "ANTHROPIC_DEFAULT_HAIKU_MODEL")
OLLAMA_SECRETS = ("OLLAMA_API_KEY", "ANTHROPIC_AUTH_TOKEN")
CLAUDE_AUTH = {  # auth type -> (secret name, label, prefix)
    "oauth": ("CLAUDE_CODE_OAUTH_TOKEN", "Subscription token", "sk-ant-oat"),
    "api": ("ANTHROPIC_API_KEY", "API key", "sk-ant-api"),
}
PROVIDERS = {"claude": "Claude", "ollama": "Ollama Cloud", "wuji-claude": "Wuji (Claude)", "wuji-opencode": "Wuji (OpenCode)", "manual": "Manual"}
MODEL_NAME = r"[A-Za-z0-9][A-Za-z0-9._:/\-]{0,127}"


def clean_key(value: str, field: str) -> str:
    """Strip whitespace anywhere (pasted tokens often wrap or end in a newline); refuse empty."""
    key = "".join(value.split())
    if not key:
        raise ValueError(f"{field}: paste a key")
    return key


def claude_preset(f: dict) -> tuple[dict, dict]:
    auth = f.get("claude_auth", "oauth")
    if auth not in CLAUDE_AUTH:
        raise ValueError("Claude: choose an auth type")
    name, label, prefix = CLAUDE_AUTH[auth]
    key = clean_key(f.get("claude_key", ""), f"Claude {label.lower()}")
    if not key.startswith(prefix):
        other = next((lbl for _, lbl, p in CLAUDE_AUTH.values() if key.startswith(p)), None)
        if other:
            raise ValueError(f"That looks like a Claude {other.lower()}, not a {label.lower()}: "
                             f"choose “{other}” as the auth type.")
        raise ValueError(f"Claude {label.lower()} should start with {prefix}…; check what you pasted.")
    return {}, {name: key}


def ollama_preset(f: dict) -> tuple[dict, dict]:
    key = clean_key(f.get("ollama_key", ""), "Ollama API key")
    if key.startswith("sk-"):
        raise ValueError("That looks like an Anthropic or OpenAI key, not an Ollama API key "
                         "(create one at ollama.com → Settings → Keys).")
    env = {"ANTHROPIC_BASE_URL": OLLAMA_URL}
    if model := f.get("ollama_model", "").strip():
        if not re.fullmatch(MODEL_NAME, model):
            raise ValueError("Default model: letters, digits and . _ : / - only, e.g. glm-5.3")
        env |= dict.fromkeys(OLLAMA_MODEL_VARS, model)
    return env, dict.fromkeys(OLLAMA_SECRETS, key)


def wuji_claude_preset(f: dict) -> tuple[dict, dict]:
    if not ah.WUJI_URL:
        raise ValueError("Wuji is not configured on this AgentHost")
    model = f.get("wuji_claude_model", "praxis-claude-sonnet").strip() or "praxis-claude-sonnet"
    if not re.fullmatch(MODEL_NAME, model):
        raise ValueError("Wuji (Claude) model: letters, digits and . _ : / - only, e.g. praxis-claude-sonnet")
    env = {
        "ANTHROPIC_BASE_URL": f"{ah.WUJI_URL}/gateway/anthropic",
        "ANTHROPIC_MODEL": model,
        "ANTHROPIC_DEFAULT_OPUS_MODEL": "praxis-claude-opus",
        "ANTHROPIC_DEFAULT_SONNET_MODEL": "praxis-claude-sonnet",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": "praxis-claude-sonnet",
    }
    return env, {}


def wuji_opencode_preset(f: dict) -> tuple[dict, dict]:
    if not ah.WUJI_URL:
        raise ValueError("Wuji is not configured on this AgentHost")
    model = f.get("wuji_opencode_model", "praxis-xl").strip() or "praxis-xl"
    if not re.fullmatch(MODEL_NAME, model):
        raise ValueError("Wuji (OpenCode) model: letters, digits and . _ : / - only, e.g. praxis-xl")
    env = {
        "OPENAI_BASE_URL": f"{ah.WUJI_URL}/gateway/openai/v1",
        "OPENAI_MODEL": model,
    }
    return env, {}


def preset_env(f: dict) -> tuple[dict, dict]:
    """(env, secrets) for the chosen provider. Only that provider's fields are read: no mixing."""
    provider = f.get("provider", "manual")
    if provider == "claude":
        return claude_preset(f)
    if provider == "ollama":
        return ollama_preset(f)
    if provider == "wuji-claude":
        return wuji_claude_preset(f)
    if provider == "wuji-opencode":
        return wuji_opencode_preset(f)
    if provider == "manual":
        env = parse_kv(f.get("env", ""), "Environment")
        if bad := [k for k in env if ah.SECRET_NAME.search(k)]:
            raise ValueError(f"Environment: {bad[0]} looks like a credential. Put this under Credentials: "
                             "Environment is shown on the agent page.")
        return env, parse_kv(f.get("secrets", ""), "Credentials")
    raise ValueError("choose a provider")


def provider_of(env: dict, secrets: list[str]) -> str:
    """Which preset an agent's variables came from, derived from the names (works for API-created agents too)."""
    for name, label, _ in CLAUDE_AUTH.values():
        if not env and secrets == [name]:
            return f"Claude ({label.lower()})"
    if ah.WUJI_URL:
        wuji_claude_envs = {"ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL",
                              "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL"}
        if (env.get("ANTHROPIC_BASE_URL") == ah.WUJI_URL + "/gateway/anthropic" and
                set(env) <= wuji_claude_envs):
            return f"Wuji (Claude) ({env.get('ANTHROPIC_MODEL', 'unknown')})"
        wuji_opencode_envs = {"OPENAI_BASE_URL", "OPENAI_MODEL"}
        if (env.get("OPENAI_BASE_URL") == ah.WUJI_URL + "/gateway/openai/v1" and
                set(env) <= wuji_opencode_envs):
            return f"Wuji (OpenCode) ({env.get('OPENAI_MODEL', 'unknown')})"
    if (env.get("ANTHROPIC_BASE_URL") == OLLAMA_URL and set(env) <= {"ANTHROPIC_BASE_URL", *OLLAMA_MODEL_VARS}
            and set(secrets) == set(OLLAMA_SECRETS)):
        return "Ollama Cloud" + (f' ({env["ANTHROPIC_MODEL"]})' if env.get("ANTHROPIC_MODEL") else "")
    return "Manual"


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
    return Response(CSS, media_type="text/css")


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
    # Secure only over HTTPS: browsers drop Secure cookies set over plain http (except localhost),
    # which made a successful login bounce straight back to the login page.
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
        + f'<td>{escape(v["forgejo_user"] or "–")}</td><td>{buttons(v["name"], v["status"])}</td></tr>'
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


def radio(name: str, value: str, label: str, checked: bool) -> str:
    return (f'<input type="radio" name="{name}" value="{value}" id="{name}-{value}"{" checked" if checked else ""}>'
            f'<label for="{name}-{value}" class="tab">{escape(label)}</label>')


@ui.get("/new")
def new_page(req: Request, values: dict | None = None, error: str | None = None):
    # Credential fields (claude_key, ollama_key, secrets) are never filled back in.
    v = {"name": "", "cpus": "1", "memory_mb": "2048", "env": "", "provider": "claude", "claude_auth": "oauth",
         "ollama_model": "", "wuji_claude_model": "praxis-claude-sonnet", "wuji_opencode_model": "praxis-xl", **(values or {})}
    provider = v["provider"] if v["provider"] in PROVIDERS else "claude"
    auth = v["claude_auth"] if v["claude_auth"] in CLAUDE_AUTH else "oauth"
    secret = 'type="password" autocomplete="new-password" spellcheck="false"'
    body = (f'<form method="post" action="{ROOT}/new" class="card">'
            f'<label>Name <input name="name" value="{escape(v["name"])}" required pattern="[a-z0-9][a-z0-9\\-]{{0,30}}">'
            '<small>Lowercase letters, digits and dashes. Also names its Forgejo user.</small></label>'
            f'<label>CPUs <input name="cpus" type="number" step="0.25" min="0.25" max="{ah.MAX_CPUS:g}" '
            f'value="{escape(v["cpus"])}" required><small>Max {ah.MAX_CPUS:g} per agent.</small></label>'
            f'<label>Memory (MB) <input name="memory_mb" type="number" step="256" min="256" max="{ah.MAX_MEMORY_MB}" '
            f'value="{escape(v["memory_mb"])}" required><small>Max {ah.MAX_MEMORY_MB} per agent.</small></label>'
            # Radios and panels are siblings so CSS (`:checked ~`) can show one panel without JavaScript.
            '<div class="providers"><b>Provider</b>'
            + "".join(radio("provider", k, lbl, k == provider) for k, lbl in PROVIDERS.items())
            + '<div class="panel p-claude">'
            + "".join(radio("claude_auth", k, lbl, k == auth) for k, (_, lbl, _) in CLAUDE_AUTH.items())
            + '<small class="a-oauth">Run <code>claude setup-token</code> on a machine logged in to your Claude '
              'account and paste the result (<code>sk-ant-oat…</code>). Stored as <code>CLAUDE_CODE_OAUTH_TOKEN</code>.</small>'
              '<small class="a-api">An Anthropic Console API key (<code>sk-ant-api…</code>). '
              'Stored as <code>ANTHROPIC_API_KEY</code>.</small>'
            f'<label>Key <input name="claude_key" {secret}></label>'
            '<small>Configures Claude Code. No environment variables are set.</small></div>'
            '<div class="panel p-ollama">'
            f'<label>Ollama API key <input name="ollama_key" {secret}><small>From ollama.com → Settings → Keys. '
            'Configures Claude Code, Codex and OpenCode to use Ollama Cloud.</small></label>'
            f'<label>Default model <input name="ollama_model" value="{escape(v["ollama_model"])}" '
            'placeholder="glm-5.3" spellcheck="false"><small>Optional, but recommended: Claude Code and Codex '
            'otherwise default to models Ollama doesn\'t have. A model set on the agent in Multica overrides it. '
            'Cloud models: ollama.com/search?c=cloud.</small></label></div>'
            '<div class="panel p-wuji-claude">'
            f'<label>Model <input name="wuji_claude_model" value="{escape(v["wuji_claude_model"])}" '
            'placeholder="praxis-claude-sonnet" spellcheck="false"><small>Endpoint name from wuji, '
            'e.g. praxis-claude-sonnet or praxis-claude-opus.</small></label></div>'
            '<div class="panel p-wuji-opencode">'
            f'<label>Model <input name="wuji_opencode_model" value="{escape(v["wuji_opencode_model"])}" '
            'placeholder="praxis-xl" spellcheck="false"><small>Endpoint name from wuji, '
            'e.g. praxis-small, praxis-fast, praxis-large, praxis-xl.</small></label></div>'
            '<div class="panel p-manual">'
            '<label>Environment <textarea name="env" rows="4" placeholder="ANTHROPIC_BASE_URL=http://ollama.lan:11434">'
            f'{escape(v["env"])}</textarea><small>One NAME=value per line. Shown on the agent page, so '
            'keys, tokens and passwords are refused here. Use it for e.g. <code>ANTHROPIC_BASE_URL</code> '
            'or <code>OPENAI_BASE_URL</code>.</small></label>'
            '<label>Credentials <textarea name="secrets" rows="3" placeholder="CLAUDE_CODE_OAUTH_TOKEN=…" '
            'autocomplete="off"></textarea><small>One NAME=value per line. Write-only: after saving, only '
            'the names are ever shown.</small></label></div></div>'
            '<button>Create and start</button></form>')
    return page("New agent", body, req, error, status=422 if error else 200)


@ui.post("/new")
async def create(req: Request):
    f = await form(req)
    try:
        env, secrets = preset_env(f)
        spec = ah.Spec(name=f.get("name", ""), cpus=f.get("cpus", ""), memory_mb=f.get("memory_mb", ""),
                       env=env, secrets=secrets)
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
    return {k: v for k, v in f.items() if k not in ("claude_key", "ollama_key", "secrets")} | {"env": env}


@ui.get("/agents/{name}")
async def detail(req: Request, name: str):
    try:
        v = await run_in_threadpool(ah.get_agent, name)
    except HTTPException as e:
        return page("Not found", "", req, problem(e), status=e.status_code)
    cpu, mem = usage(v)
    rows = [("Status", badge(v["status"])), ("Provider", escape(provider_of(v["env"], v["secrets"]))),
            ("CPU", cpu), ("Memory", mem),
            ("Forgejo user", escape(v["forgejo_user"] or "–")),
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


CSS = """
body{font:15px/1.45 system-ui,sans-serif;margin:0;color:#1d1d1f;background:#f6f6f4}
header{display:flex;gap:1.5rem;align-items:center;padding:.6rem 1.5rem;background:#1d1d1f;color:#fff}
nav{display:flex;gap:1rem;align-items:center;flex:1}nav a{color:#ddd}nav form{margin-left:auto}
main{max-width:960px;margin:1.5rem auto;padding:0 1.5rem}h1{font-size:1.4rem}
table{border-collapse:collapse;width:100%;background:#fff}th,td{text-align:left;padding:.45rem .7rem;
border-bottom:1px solid #e4e4e0;vertical-align:top}th{font-weight:600;color:#555}
pre{margin:0;white-space:pre-wrap;word-break:break-all;font-size:13px}
.card{background:#fff;padding:1.2rem;border:1px solid #e4e4e0;max-width:560px}
label{display:block;margin-bottom:1rem;font-weight:600}small{display:block;font-weight:400;color:#666}
input,textarea{display:block;width:100%;box-sizing:border-box;font:inherit;padding:.35rem;margin-top:.2rem}
textarea{font-family:ui-monospace,monospace;font-size:13px}
button,.btn{font:inherit;padding:.3rem .8rem;border:1px solid #888;background:#fff;color:#1d1d1f;
cursor:pointer;text-decoration:none;display:inline-block;border-radius:3px}
.danger{background:#b3261e;color:#fff;border-color:#b3261e}
.ok{background:#e3f4e1;padding:.6rem}.err{background:#fbe4e2;padding:.6rem;margin-bottom:1rem}
.muted{color:#666}.s{padding:.05rem .45rem;border-radius:3px;background:#ddd;font-size:13px}
.providers{border-top:1px solid #e4e4e0;padding-top:.8rem;margin-bottom:1rem}.providers>b{display:block}
input[type=radio]{position:absolute;opacity:0;width:auto}
.tab{display:inline-block;margin:.4rem .3rem .6rem 0;padding:.25rem .7rem;border:1px solid #888;border-radius:3px;
font-weight:400;cursor:pointer}input[type=radio]:checked+.tab{background:#1d1d1f;color:#fff;border-color:#1d1d1f}
input[type=radio]:focus-visible+.tab{outline:2px solid #4a7fd6}
.panel,.panel small.a-oauth,.panel small.a-api{display:none}
#provider-claude:checked~.p-claude,#provider-ollama:checked~.p-ollama,#provider-wuji-claude:checked~.p-wuji-claude,#provider-wuji-opencode:checked~.p-wuji-opencode,#provider-manual:checked~.p-manual{display:block}
#claude_auth-oauth:checked~.a-oauth,#claude_auth-api:checked~.a-api{display:block}
.s-running{background:#cdeccb}.s-exited,.s-missing,.s-dead{background:#f6d2cf}.s-restarting{background:#fbe8b5}
"""
