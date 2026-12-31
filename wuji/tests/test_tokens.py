# SPDX-License-Identifier: AGPL-3.0-only
import json
import stat

import httpx
import pytest

from wuji.proxy import create_app
from wuji.tokens import TokenError, TokenStore

ADMIN = "a" * 40


def streamed(status, body):
    return httpx.Response(
        status,
        headers={"content-type": "application/json"},
        stream=httpx.ByteStream(json.dumps(body).encode()),
    )


@pytest.fixture
def seen():
    return []


@pytest.fixture
def store():
    return TokenStore(None)


@pytest.fixture
def app(seen, store):
    def handler(request):
        seen.append(request)
        return streamed(200, {"ok": True})

    upstream = httpx.AsyncClient(base_url="http://mlflow.test", transport=httpx.MockTransport(handler))
    return create_app(upstream, None, tokens=store, admin_token=ADMIN)


async def req(app, method, path, **kw):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://wuji") as c:
        return await c.request(method, path, **kw)


def admin(**headers):
    return {"authorization": f"Bearer {ADMIN}", **headers}


async def issue(app, name="bernard-north"):
    r = await req(app, "POST", "/tokens", json={"name": name}, headers=admin())
    assert r.status_code == 201, r.text
    return r.json()


# --- Done when: a call with a valid token is forwarded, one without is rejected ---


async def test_valid_token_is_forwarded_and_not_passed_on(app, seen):
    tok = (await issue(app))["token"]
    r = await req(
        app,
        "POST",
        "/gateway/anthropic/v1/messages",
        json={"model": "praxis-claude-sonnet"},
        headers={"x-wuji-token": tok, "authorization": "Bearer sk-ant-oat01-login"},
    )
    assert r.status_code == 200
    (fwd,) = seen
    assert "x-wuji-token" not in fwd.headers
    # The Claude login still goes through untouched
    assert fwd.headers["authorization"] == "Bearer sk-ant-oat01-login"


async def test_token_as_bearer_on_openai_route_is_forwarded_and_stripped(app, seen):
    # opencode puts its apiKey in Authorization; that can simply be the wuji token
    tok = (await issue(app))["token"]
    r = await req(
        app,
        "POST",
        "/gateway/openai/v1/chat/completions",
        json={"model": "praxis-xl"},
        headers={"authorization": f"Bearer {tok}"},
    )
    assert r.status_code == 200
    assert "authorization" not in seen[0].headers


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"x-wuji-token": "wuji_not-a-real-token"},
        {"x-wuji-token": "something-else"},
        {"authorization": "Bearer wuji_forged"},
        {"authorization": "Bearer sk-ant-oat01-login"},  # a Claude login alone is not enough
        {"x-wuji-token": ADMIN},  # the admin token is not an agent token
    ],
)
@pytest.mark.parametrize(
    "path", ["/gateway/anthropic/v1/messages", "/gateway/openai/v1/chat/completions"]
)
async def test_call_without_valid_token_is_rejected(app, seen, headers, path):
    await issue(app)  # a token exists, but the caller doesn't have it
    r = await req(app, "POST", path, json={"model": "praxis-xl"}, headers=headers)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert seen == []


async def test_revoked_token_is_rejected_others_keep_working(app, seen):
    a = await issue(app, "agent-a")
    b = await issue(app, "agent-b")

    r = await req(app, "DELETE", f"/tokens/{a['id']}", headers=admin())
    assert r.status_code == 200
    assert r.json() == {"id": a["id"], "name": "agent-a", "created_at": a["created_at"], "revoked": True}

    path, body = "/gateway/openai/v1/chat/completions", {"model": "praxis-xl"}
    assert (await req(app, "POST", path, json=body, headers={"x-wuji-token": a["token"]})).status_code == 401
    assert (await req(app, "POST", path, json=body, headers={"x-wuji-token": b["token"]})).status_code == 200
    assert len(seen) == 1

    # Revoking again: nothing to revoke
    assert (await req(app, "DELETE", f"/tokens/{a['id']}", headers=admin())).status_code == 404


async def test_health_needs_no_token(app):
    assert (await req(app, "GET", "/health")).status_code == 200


# --- admin API ---


async def test_issue_and_list(app):
    t = await issue(app, "bernard-north")
    assert t["token"].startswith("wuji_")
    assert set(t) == {"id", "name", "created_at", "token"}

    r = await req(app, "GET", "/tokens", headers=admin())
    assert r.status_code == 200
    (listed,) = r.json()["tokens"]
    assert listed == {"id": t["id"], "name": "bernard-north", "created_at": t["created_at"]}
    assert t["token"] not in r.text


async def test_each_issue_gives_a_new_token(app):
    a, b = await issue(app, "same"), await issue(app, "same")
    assert a["token"] != b["token"] and a["id"] != b["id"]


@pytest.mark.parametrize(
    "headers",
    [{}, {"authorization": "Bearer wrong"}, {"authorization": f"Basic {ADMIN}"}],
)
async def test_admin_api_needs_admin_token(app, store, headers):
    tok = (await issue(app))["token"]
    for method, path, kw in [
        ("POST", "/tokens", {"json": {"name": "x"}}),
        ("GET", "/tokens", {}),
        ("DELETE", f"/tokens/{store.list()[0].id}", {}),
    ]:
        r = await req(app, method, path, headers=headers, **kw)
        assert r.status_code == 401, (method, path)
    # nor does an agent token open it
    r = await req(app, "GET", "/tokens", headers={"authorization": f"Bearer {tok}"})
    assert r.status_code == 401
    assert len(store) == 1


@pytest.mark.parametrize("body", [{}, {"name": ""}, {"name": "has space"}, {"name": 5}, [], "x"])
async def test_issue_rejects_bad_names(app, body):
    r = await req(app, "POST", "/tokens", json=body, headers=admin())
    assert r.status_code == 400


async def test_admin_api_off_without_admin_token(store):
    upstream = httpx.AsyncClient(base_url="http://mlflow.test", transport=httpx.MockTransport(lambda r: streamed(200, {})))
    app = create_app(upstream, None, tokens=store)
    r = await req(app, "POST", "/tokens", json={"name": "x"}, headers={"authorization": "Bearer "})
    assert r.status_code == 404
    assert len(store) == 0


# --- store ---


def test_store_persists_hashes_only(tmp_path):
    path = tmp_path / "data" / "tokens.json"
    s = TokenStore(path)
    rec, tok = s.create("bernard-north")
    other, other_tok = s.create("richard-north")

    text = path.read_text()
    assert tok not in text and other_tok not in text
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    reloaded = TokenStore(path)
    assert reloaded.check(tok).id == rec.id
    assert reloaded.revoke(rec.id) is not None

    again = TokenStore(path)
    assert again.check(tok) is None
    assert again.check(other_tok).name == "richard-north"


def test_check_ignores_junk():
    s = TokenStore(None)
    assert s.check(None) is None
    assert s.check("") is None
    assert s.check("wuji_") is None


def test_bad_name_raises():
    with pytest.raises(TokenError):
        TokenStore(None).create("../etc")
