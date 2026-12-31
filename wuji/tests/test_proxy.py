# SPDX-License-Identifier: AGPL-3.0-only
import asyncio
import json

import httpx
import pytest

from wuji.proxy import DUMMY_API_KEY
from wuji.proxy import create_app as _create_app
from wuji.tagging import CallLabels
from wuji.tokens import TokenStore

STORE = TokenStore(None)
_, AGENT_TOKEN = STORE.create("test-agent")


def create_app(upstream, tagger, mlflow_health=None):
    return _create_app(upstream, tagger, mlflow_health, tokens=STORE)


class RecordingTagger:
    def __init__(self):
        self.calls: list[CallLabels] = []

    def schedule(self, labels: CallLabels) -> None:
        self.calls.append(labels)


def streamed(status, *, json_body=None, content=b"", headers=None):
    """A response whose body is still unread, like one from a real socket."""
    import json as _json

    headers = dict(headers or {})
    if json_body is not None:
        content = _json.dumps(json_body).encode()
        headers.setdefault("content-type", "application/json")
    return httpx.Response(status, headers=headers, stream=httpx.ByteStream(content))


def make_upstream(handler):
    return httpx.AsyncClient(base_url="http://mlflow.test", transport=httpx.MockTransport(handler))


async def call(app, method, path, **kw):
    """A call from an agent holding a valid wuji token."""
    kw["headers"] = {"x-wuji-token": AGENT_TOKEN, **(kw.get("headers") or {})}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://wuji") as c:
        return await c.request(method, path, **kw)


@pytest.fixture
def seen():
    return []


@pytest.fixture
def upstream(seen):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return streamed(200, json_body={"ok": True, "path": request.url.path})

    return make_upstream(handler)


async def test_anthropic_route_forwards_and_adds_dummy_key(upstream, seen):
    tagger = RecordingTagger()
    app = create_app(upstream, tagger)
    body = {"model": "praxis-claude-sonnet", "messages": []}
    r = await call(
        app,
        "POST",
        "/gateway/anthropic/v1/messages?beta=true",
        json=body,
        headers={
            "authorization": "Bearer sk-ant-oat01-login",
            "user-agent": "claude-cli/2.1.346 (external, cli)",
            "anthropic-beta": "oauth-2025-04-20",
            "x-multica-agent": "bernard-north",
            "x-multica-run-id": "run-123",
            "x-multica-issue": "PRAX-6",
        },
    )
    assert r.status_code == 200
    (req,) = seen
    assert req.url.path == "/gateway/anthropic/v1/messages"
    assert req.url.query == b"beta=true"
    assert json.loads(req.content) == body
    # Login and provider headers pass through unchanged
    assert req.headers["authorization"] == "Bearer sk-ant-oat01-login"
    assert req.headers["anthropic-beta"] == "oauth-2025-04-20"
    assert req.headers["user-agent"].startswith("claude-cli/")
    # Dummy key makes MLflow forward the login instead of its stored key
    assert req.headers["x-api-key"] == DUMMY_API_KEY
    # Labels never leave wuji; the caller header is an opaque per-call id
    assert not any(k.startswith(("x-multica-", "x-wuji-")) for k in req.headers)
    assert req.headers["x-mlflow-gateway-caller"].startswith("wuji/")

    (labels,) = tagger.calls
    assert labels.endpoint == "praxis-claude-sonnet"
    assert labels.caller == req.headers["x-mlflow-gateway-caller"]
    assert labels.tags == {
        "wuji.call_id": labels.call_id,
        "wuji.token": "test-agent",
        "wuji.client": "claude-cli",
        "multica.agent": "bernard-north",
        "multica.run_id": "run-123",
        "multica.issue": "PRAX-6",
    }


async def test_existing_api_key_is_kept(upstream, seen):
    app = create_app(upstream, RecordingTagger())
    await call(
        app,
        "POST",
        "/gateway/anthropic/v1/messages",
        json={"model": "praxis-claude-opus"},
        headers={"x-api-key": "caller-key"},
    )
    assert seen[0].headers["x-api-key"] == "caller-key"


async def test_openai_route_has_no_dummy_key(upstream, seen):
    tagger = RecordingTagger()
    app = create_app(upstream, tagger)
    r = await call(
        app,
        "POST",
        "/gateway/openai/v1/chat/completions",
        json={"model": "praxis-xl", "messages": [], "stream": True},
        headers={"authorization": "Bearer unused", "user-agent": "opencode/1.19.6"},
    )
    assert r.status_code == 200
    assert "x-api-key" not in seen[0].headers
    assert tagger.calls[0].endpoint == "praxis-xl"
    assert tagger.calls[0].tags["wuji.client"] == "opencode"
    assert "multica.agent" not in tagger.calls[0].tags


@pytest.mark.parametrize(
    "path",
    ["/gateway/mlflow/v1/chat/completions", "/api/2.0/mlflow/experiments/list", "/ajax-api/x", "/"],
)
async def test_other_paths_are_not_forwarded(upstream, seen, path):
    app = create_app(upstream, RecordingTagger())
    r = await call(app, "POST", path, json={})
    assert r.status_code == 404
    assert seen == []


async def raw_get(app, raw_path: bytes) -> int:
    """A GET straight into the ASGI app, as uvicorn hands it over: no client tidies the path."""
    from urllib.parse import unquote

    path, _, query = raw_path.partition(b"?")
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
        "scheme": "http", "path": unquote(path.decode("latin-1")), "raw_path": path,
        "query_string": query, "root_path": "", "server": ("wuji", 8080), "client": ("10.0.0.9", 4000),
        "headers": [(b"host", b"wuji"), (b"x-wuji-token", AGENT_TOKEN.encode())],
    }
    started, asked = [], []

    async def receive():
        if not asked:  # the (empty) body once; after that the client just stays connected
            asked.append(1)
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.Event().wait()

    async def send(message):
        if message["type"] == "http.response.start":
            started.append(message["status"])

    await app(scope, receive, send)
    return started[0]


# Each would reach MLflow outside the two routes if it were normalised and forwarded (PRAX-137).
ESCAPES = [
    b"/gateway/openai/v1/../../../api/2.0/mlflow/experiments/search",
    b"/gateway/openai/v1/%2e%2e/%2e%2e/%2e%2e/api/2.0/mlflow/experiments/search",
    b"/gateway/openai/v1/%2E%2E/%2E%2E/%2E%2E/api/2.0/mlflow/traces",
    b"/gateway/anthropic/..%2f..%2fapi/2.0/mlflow/experiments/search",
    b"/gateway/anthropic/v1/%2f..%2f../api",
    b"/gateway/anthropic/v1/messages/..",
    b"/gateway/openai/v1/./chat/completions",
    b"/gateway/openai/v1//chat/completions",
    b"/gateway/openai/v1/..%5c..%5capi",
    b"/gateway/openai/v1/..\\..\\api",
    b"/gateway/openai/v1/.%2e/.%2e/.%2e/api/2.0/mlflow/experiments/search",
    b"/gateway/openai/v1/chat/../../../api/2.0/mlflow/experiments/search?x=1",
]


@pytest.mark.parametrize("raw_path", ESCAPES)
async def test_paths_that_could_leave_their_route_are_refused(upstream, seen, raw_path):
    app = create_app(upstream, RecordingTagger())
    assert await raw_get(app, raw_path) == 404
    assert seen == []


async def test_plain_paths_still_forward(upstream, seen):
    app = create_app(upstream, RecordingTagger())
    assert await raw_get(app, b"/gateway/openai/v1/chat/completions") == 200
    assert await raw_get(app, b"/gateway/anthropic/v1/messages/") == 200
    assert [r.url.path for r in seen] == ["/gateway/openai/v1/chat/completions", "/gateway/anthropic/v1/messages/"]


async def test_untraced_paths_are_forwarded_but_not_tagged(upstream, seen):
    tagger = RecordingTagger()
    app = create_app(upstream, tagger)
    r = await call(
        app,
        "POST",
        "/gateway/anthropic/v1/messages/count_tokens",
        json={"model": "praxis-claude-sonnet"},
    )
    assert r.status_code == 200
    assert len(seen) == 1
    assert tagger.calls == []


async def test_streaming_body_and_status_pass_through():
    chunks = [b"data: {\"a\":1}\n\n", b"data: [DONE]\n\n"]

    def handler(request):
        return httpx.Response(
            429,
            headers={"content-type": "text/event-stream", "retry-after": "3"},
            stream=httpx.ByteStream(b"".join(chunks)),
        )

    app = create_app(make_upstream(handler), None)
    r = await call(app, "POST", "/gateway/openai/v1/chat/completions", json={"model": "praxis-xl"})
    assert r.status_code == 429
    assert r.headers["retry-after"] == "3"
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.content == b"".join(chunks)


async def test_compressed_body_is_passed_through_raw():
    import gzip

    payload = gzip.compress(b'{"id":"msg_1"}')

    def handler(request):
        return streamed(
            200,
            headers={"content-encoding": "gzip", "content-type": "application/json"},
            content=payload,
        )

    app = create_app(make_upstream(handler), None)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://wuji", headers={"x-wuji-token": AGENT_TOKEN}
    ) as c:
        r = await c.post("/gateway/anthropic/v1/messages", json={"model": "m"})
        assert r.headers["content-encoding"] == "gzip"
        assert r.json() == {"id": "msg_1"}  # httpx decodes; bytes on the wire were gzip


async def test_upstream_down_returns_502():
    def handler(request):
        raise httpx.ConnectError("refused")

    app = create_app(make_upstream(handler), None)
    r = await call(app, "POST", "/gateway/openai/v1/chat/completions", json={"model": "x"})
    assert r.status_code == 502


async def test_health():
    async def up():
        return True

    async def down():
        return False

    app = create_app(make_upstream(lambda r: streamed(200)), None, mlflow_health=up)
    assert (await call(app, "GET", "/health")).json() == {"status": "ok"}
    assert (await call(app, "GET", "/health?deep=1")).json()["mlflow"] == "ok"

    app = create_app(make_upstream(lambda r: streamed(200)), None, mlflow_health=down)
    r = await call(app, "GET", "/health?deep=1")
    assert r.status_code == 503


# --- models: listing, provider names, unknown models ------------------------------

from wuji.reconcile import Entry, ModelIndex  # noqa: E402

UNKNOWN = {"detail": {"error_code": "RESOURCE_DOES_NOT_EXIST",
                      "message": "GatewayEndpoint not found (name='x')"}}


class FakeSyncer:
    def __init__(self, entries, found=None, on_demand=False):
        self.index = ModelIndex(entries)
        self.found = found  # what ensure() turns up
        self.on_demand = on_demand
        self.ensured: list[tuple[str, bool]] = []
        self.discarded: list[Entry] = []

    async def ensure(self, model, anthropic):
        self.ensured.append((model, anthropic))
        if self.found is not None:
            self.index = self.index.with_entry(self.found)
        return self.found, self.on_demand

    async def discard(self, entry):
        self.discarded.append(entry)


ENTRIES = [
    Entry("praxis-xl", "praxis-xl", "glm-5.3", "ollama-cloud", "ollama", alias=True),
    Entry("gpt-oss:20b", "gpt-oss_20b", "gpt-oss:20b", "ollama-cloud", "ollama"),
    Entry("glm-5.3", "glm-5.3", "glm-5.3", "ollama-cloud", "ollama"),
    Entry("claude-sonnet-5-5", "claude-sonnet-5-5", "claude-sonnet-5-5", "anthropic-placeholder", "anthropic"),
]


def app_with(upstream, syncer, tagger=None):
    return _create_app(upstream, tagger, None, tokens=STORE, syncer=syncer)


async def test_model_lists(upstream, seen):
    app = app_with(upstream, FakeSyncer(ENTRIES))
    r = await call(app, "GET", "/gateway/openai/v1/models")
    assert r.status_code == 200
    assert r.json() == {"object": "list", "data": [
        {"id": "praxis-xl", "object": "model", "created": 0, "owned_by": "ollama-cloud"},
        {"id": "gpt-oss:20b", "object": "model", "created": 0, "owned_by": "ollama-cloud"},
        {"id": "glm-5.3", "object": "model", "created": 0, "owned_by": "ollama-cloud"},
    ]}
    r = await call(app, "GET", "/gateway/anthropic/v1/models")
    assert [m["id"] for m in r.json()["data"]] == ["claude-sonnet-5-5"]
    assert r.json()["has_more"] is False and r.json()["first_id"] == "claude-sonnet-5-5"
    assert seen == []  # answered by wuji; MLflow's gateway has no such route


async def test_model_lists_need_a_token(upstream):
    app = app_with(upstream, FakeSyncer(ENTRIES))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://wuji") as c:
        assert (await c.get("/gateway/openai/v1/models")).status_code == 401
        r = await c.get("/gateway/openai/v1/models", headers={"authorization": f"Bearer {AGENT_TOKEN}"})
        assert r.status_code == 200  # opencode sends the token as its API key


async def test_provider_name_is_rewritten_to_endpoint(upstream, seen):
    tagger = RecordingTagger()
    app = app_with(upstream, FakeSyncer(ENTRIES), tagger)
    body = {"model": "gpt-oss:20b", "messages": [{"role": "user", "content": "héllo"}], "temperature": 0.25}
    r = await call(app, "POST", "/gateway/openai/v1/chat/completions", json=body)
    assert r.status_code == 200
    sent = json.loads(seen[0].content)
    assert sent == {**body, "model": "gpt-oss_20b"}
    assert tagger.calls[0].endpoint == "gpt-oss_20b"  # traces live under the endpoint's experiment


async def test_endpoint_names_and_unknown_names_pass_unchanged(upstream, seen):
    app = app_with(upstream, FakeSyncer(ENTRIES))
    for model in ("glm-5.3", "praxis-xl", "jev-evaluator"):
        raw = json.dumps({"model": model, "messages": []}, indent=2).encode()
        await call(app, "POST", "/gateway/openai/v1/chat/completions", content=raw,
                   headers={"content-type": "application/json"})
        assert seen[-1].content == raw  # byte for byte


def unknown_then_ok(seen):
    def handler(request):
        seen.append(request)
        if len(seen) == 1:
            return streamed(404, json_body=UNKNOWN)
        return streamed(200, json_body={"ok": True})
    return make_upstream(handler)


async def test_unknown_model_syncs_and_retries(seen):
    new = Entry("glm-6:big", "glm-6_big", "glm-6:big", "ollama-cloud", "ollama")
    syncer = FakeSyncer(ENTRIES, found=new)
    tagger = RecordingTagger()
    app = app_with(unknown_then_ok(seen), syncer, tagger)
    r = await call(app, "POST", "/gateway/openai/v1/chat/completions", json={"model": "glm-6:big"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert syncer.ensured == [("glm-6:big", False)]
    assert [json.loads(s.content)["model"] for s in seen] == ["glm-6:big", "glm-6_big"]
    assert len({s.headers["x-mlflow-gateway-caller"] for s in seen}) == 1
    assert tagger.calls[0].endpoint == "glm-6_big"


async def test_still_unknown_model_returns_mlflows_404(seen):
    def handler(request):
        seen.append(request)
        return streamed(404, json_body=UNKNOWN, headers={"x-request-id": "r1"})
    syncer = FakeSyncer(ENTRIES)
    app = app_with(make_upstream(handler), syncer)
    r = await call(app, "POST", "/gateway/anthropic/v1/messages", json={"model": "claude-nope"})
    assert r.status_code == 404 and r.json() == UNKNOWN and r.headers["x-request-id"] == "r1"
    assert syncer.ensured == [("claude-nope", True)] and len(seen) == 1


async def test_on_demand_endpoint_dropped_when_provider_rejects(seen):
    def handler(request):
        seen.append(request)
        if len(seen) == 1:
            return streamed(404, json_body=UNKNOWN)
        return streamed(404, json_body={"type": "error", "error": {"type": "not_found_error"}})
    made = Entry("claude-typo", "claude-typo", "claude-typo", "anthropic-placeholder", "anthropic")
    syncer = FakeSyncer(ENTRIES, found=made, on_demand=True)
    tagger = RecordingTagger()
    app = app_with(make_upstream(handler), syncer, tagger)
    r = await call(app, "POST", "/gateway/anthropic/v1/messages", json={"model": "claude-typo"})
    assert r.status_code == 404 and r.json()["error"]["type"] == "not_found_error"
    assert syncer.discarded == [made] and tagger.calls == []


async def test_other_404s_do_not_sync(seen):
    def handler(request):
        seen.append(request)
        return streamed(404, json_body={"error": "provider says no"})
    syncer = FakeSyncer(ENTRIES)
    app = app_with(make_upstream(handler), syncer)
    r = await call(app, "POST", "/gateway/openai/v1/chat/completions", json={"model": "glm-5.3"})
    assert r.status_code == 404 and r.json() == {"error": "provider says no"}
    assert syncer.ensured == []
