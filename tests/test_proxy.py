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
