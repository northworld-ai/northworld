# SPDX-License-Identifier: AGPL-3.0-only
"""The forwarding proxy.

Forwards agent model calls to the MLflow AI Gateway unchanged, on two routes:

  /gateway/anthropic/...   Anthropic Messages format (Claude Code)
  /gateway/openai/v1/...   OpenAI-compatible passthrough (opencode)

`/gateway/mlflow/v1` is deliberately not exposed: it drops reasoning output (PRAX-8).

wuji adds no provider keys. On the Anthropic route it adds a dummy `x-api-key`
when the caller sent none, which makes MLflow forward the caller's own Claude
login instead of swapping in its stored key.

Every forwarded call needs a wuji token (see tokens.py), sent as `X-Wuji-Token`
or, on any route, as `Authorization: Bearer wuji_...`. Calls without a valid
token get 401 and never reach MLflow. The token is never forwarded.

Models (see reconcile.py and sync.py): a call's `model` is the provider's model name
(or an alias). MLflow endpoint names cannot contain e.g. `:`, so wuji rewrites the
name to its endpoint (`gpt-oss:20b` -> `gpt-oss_20b`) before forwarding. When MLflow
reports the model unknown, wuji syncs with the providers once and retries.

  GET /gateway/openai/v1/models      the models usable on the OpenAI route (OpenAI format)
  GET /gateway/anthropic/v1/models   the models usable on the Anthropic route (Anthropic format)

  GET /health                        no token needed; `?deep=1` also asks MLflow

The token admin API, for the rookery, is not here: it is admin.py's app, on a listener
of its own that the agents cannot reach. This app has no /tokens at all.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import AsyncIterator

import httpx
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from .reconcile import Entry, ModelIndex
from .tagging import CallLabels, Tagger, caller_for
from .tokens import TOKEN_PREFIX, TokenStore

log = logging.getLogger("wuji.proxy")

ANTHROPIC_PREFIX = "/gateway/anthropic"
OPENAI_PREFIX = "/gateway/openai/v1"
ROUTE_PREFIXES = (ANTHROPIC_PREFIX, OPENAI_PREFIX)


def _plain_path(request: Request) -> bool:
    """False for a path that could leave its route once forwarded: a `.` or `..` segment (also
    percent-encoded), an empty segment (`//`), a backslash, or an encoded slash. Such a path is
    refused, never normalised: the route is checked on exactly the path that goes upstream."""
    raw = (request.scope.get("raw_path") or b"").lower()
    if b"%2f" in raw or b"%5c" in raw:
        return False
    path = request.url.path
    if "\\" in path:
        return False
    segments = path.split("/")[1:]
    if any(s in (".", "..") for s in segments):
        return False
    return "" not in segments[:-1]  # a trailing slash is fine, `//` is not

DUMMY_API_KEY = "wuji-passthrough"
CALLER_HEADER = "x-mlflow-gateway-caller"
TOKEN_HEADER = "x-wuji-token"

# Labels the runtime sends; wuji turns them into trace tags and never forwards them
# (MLflow passes client headers on to the provider).
LABEL_HEADERS = {
    "x-multica-agent": "multica.agent",
    "x-multica-run-id": "multica.run_id",
    "x-multica-issue": "multica.issue",
}
MAX_LABEL_LEN = 256

HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}

# Calls on these paths produce a gateway trace; only these get tagged.
TRACED_PATHS = re.compile(
    r"^(?:/gateway/anthropic/v1/messages|/gateway/openai/v1/(?:chat/completions|responses|embeddings))$"
)


def _bearer(value: str | None) -> str | None:
    if value and value[:7].lower() == "bearer ":
        return value[7:].strip()
    return None


def _wuji_token(request: Request) -> str | None:
    """The wuji token the caller sent, if any."""
    if token := request.headers.get(TOKEN_HEADER, "").strip():
        return token
    bearer = _bearer(request.headers.get("authorization"))
    if bearer and bearer.startswith(TOKEN_PREFIX):
        return bearer
    return None


def _request_headers(request: Request, call_id: str) -> tuple[dict[str, str], dict[str, str]]:
    """Headers to forward, and the label tags extracted from the request."""
    out: dict[str, str] = {}
    labels: dict[str, str] = {}
    for key, value in request.headers.items():
        k = key.lower()
        if k == "authorization" and (_bearer(value) or "").startswith(TOKEN_PREFIX):
            continue  # a wuji token, not a provider login
        if k in LABEL_HEADERS:
            v = value.strip()
            if v:
                labels[LABEL_HEADERS[k]] = v[:MAX_LABEL_LEN]
            continue
        if k.startswith("x-wuji-") or k in HOP_BY_HOP or k in ("host", "content-length"):
            continue
        if k == CALLER_HEADER:
            continue  # replaced below
        out[k] = value
    out[CALLER_HEADER] = caller_for(call_id)
    if request.url.path.startswith(ANTHROPIC_PREFIX) and "x-api-key" not in out:
        out["x-api-key"] = DUMMY_API_KEY
    return out, labels


def _response_headers(resp: httpx.Response) -> dict[str, str]:
    # Body bytes are passed through raw (still compressed if upstream compressed
    # them), so content-encoding stays; content-length is dropped because the
    # response is re-chunked.
    return {
        k: v
        for k, v in resp.headers.items()
        if k.lower() not in HOP_BY_HOP and k.lower() != "content-length"
    }


def _model_from_body(body: bytes) -> str | None:
    try:
        model = json.loads(body).get("model")
    except (ValueError, AttributeError):
        return None
    return model if isinstance(model, str) else None


def _with_model(body: bytes, model: str) -> bytes:
    data = json.loads(body)
    data["model"] = model
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


def _is_unknown_endpoint(resp: httpx.Response) -> bool:
    """MLflow's answer when no gateway endpoint has the requested name."""
    return resp.status_code == 404 and b"GatewayEndpoint not found" in resp.content


def _openai_models(entries: list[Entry]) -> dict:
    return {
        "object": "list",
        "data": [
            {"id": e.name, "object": "model", "created": 0, "owned_by": e.connection}
            for e in entries
        ],
    }


def _anthropic_models(entries: list[Entry]) -> dict:
    data = [
        {"type": "model", "id": e.name, "display_name": e.name, "created_at": "1970-01-01T00:00:00Z"}
        for e in entries
    ]
    return {
        "data": data,
        "has_more": False,
        "first_id": data[0]["id"] if data else None,
        "last_id": data[-1]["id"] if data else None,
    }


def _client_product(user_agent: str) -> str | None:
    product = user_agent.split("/")[0].strip()
    return product[:MAX_LABEL_LEN] or None


async def _schedule(tagger: Tagger, call: CallLabels) -> None:
    tagger.schedule(call)


def _unauthorized(message: str) -> JSONResponse:
    return JSONResponse(
        {"error": message}, status_code=401, headers={"www-authenticate": "Bearer"}
    )


def health_endpoint(mlflow_health=None):
    """GET /health, on both apps (this one and admin.py's)."""

    async def health(request: Request) -> Response:
        body = {"status": "ok"}
        if request.query_params.get("deep") and mlflow_health is not None:
            try:
                up = await mlflow_health()
            except Exception as e:  # noqa: BLE001
                up = False
                body["error"] = type(e).__name__
            body["mlflow"] = "ok" if up else "unreachable"
            if not up:
                body["status"] = "degraded"
                return JSONResponse(body, status_code=503)
        return JSONResponse(body)

    return health


def create_app(
    upstream: httpx.AsyncClient,
    tagger: Tagger | None,
    mlflow_health=None,
    *,
    tokens: TokenStore,
    syncer=None,
) -> Starlette:
    """The gateway: `upstream` must have base_url set to the MLflow server.

    `tokens` is only checked here; admin.py's app issues and revokes them.
    `syncer` (sync.Syncer) supplies the model index; without it model names pass
    through unchanged and the model lists are empty.
    """

    def index() -> ModelIndex:
        return syncer.index if syncer is not None else ModelIndex()

    def check_token(request: Request):
        token = _wuji_token(request)
        caller = tokens.check(token)
        if caller is None:
            log.info(
                "rejected %s %s: %s wuji token",
                request.method,
                request.url.path,
                "invalid" if token else "no",
            )
        return caller

    async def list_models(request: Request) -> Response:
        if check_token(request) is None:
            return _unauthorized("a valid wuji token is required (X-Wuji-Token header)")
        if request.url.path.startswith(ANTHROPIC_PREFIX):
            return JSONResponse(_anthropic_models(index().for_route(anthropic=True)))
        return JSONResponse(_openai_models(index().for_route(anthropic=False)))

    async def forward(request: Request) -> Response:
        path = request.url.path
        if not _plain_path(request) or not any(path == p or path.startswith(p + "/") for p in ROUTE_PREFIXES):
            return JSONResponse({"error": "not found"}, status_code=404)

        caller = check_token(request)
        if caller is None:
            return _unauthorized("a valid wuji token is required (X-Wuji-Token header)")

        call_id = uuid.uuid4().hex
        headers, labels = _request_headers(request, call_id)
        body = await request.body()
        requested = _model_from_body(body) if request.method == "POST" else None
        anthropic = path.startswith(ANTHROPIC_PREFIX)

        def as_endpoint(entry: Entry | None) -> tuple[bytes, str | None]:
            """The body to send, and the endpoint it names."""
            if entry is None or entry.endpoint == requested:
                return body, requested
            return _with_model(body, entry.endpoint), entry.endpoint

        url = httpx.URL(path=path, query=request.url.query.encode())
        if url.path != path:  # httpx would send another path than the one checked above
            return JSONResponse({"error": "not found"}, status_code=404)

        async def send(content: bytes) -> httpx.Response:
            req = upstream.build_request(request.method, url, headers=headers, content=content)
            return await upstream.send(req, stream=True)

        content, model = as_endpoint(index().resolve(requested) if requested else None)
        try:
            resp = await send(content)
            if resp.status_code == 404 and requested and syncer is not None:
                await resp.aread()
                if _is_unknown_endpoint(resp):
                    entry, on_demand = await syncer.ensure(requested, anthropic)
                    if entry is not None:
                        content, model = as_endpoint(entry)
                        retry = await send(content)
                        resp = retry
                        if on_demand and retry.status_code == 404:
                            # The provider does not know the name either: undo, no trace to tag.
                            await syncer.discard(entry)
                            model = None
        except httpx.HTTPError as e:
            log.warning("upstream error for %s %s: %r", request.method, path, e)
            return JSONResponse(
                {"error": "upstream unavailable", "detail": type(e).__name__}, status_code=502
            )

        task = None
        if tagger is not None and model and TRACED_PATHS.match(path):
            tags = {"wuji.call_id": call_id, "wuji.token": caller.name, **labels}
            if product := _client_product(request.headers.get("user-agent", "")):
                tags["wuji.client"] = product
            call = CallLabels(call_id=call_id, endpoint=model, tags=tags)
            # async so it runs on the event loop, not in Starlette's threadpool
            task = BackgroundTask(_schedule, tagger, call)

        log.info(
            "%s %s model=%s status=%s call=%s token=%s agent=%s run=%s",
            request.method,
            path,
            requested if model in (requested, None) else f"{requested}->{model}",
            resp.status_code,
            call_id,
            caller.name,
            labels.get("multica.agent", "-"),
            labels.get("multica.run_id", "-"),
        )

        if resp.is_stream_consumed:
            # A 404 read above and not retried: its body is already decoded.
            hdrs = {k: v for k, v in _response_headers(resp).items() if k.lower() != "content-encoding"}
            return Response(resp.content, status_code=resp.status_code, headers=hdrs, background=task)

        async def body_iter() -> AsyncIterator[bytes]:
            try:
                async for chunk in resp.aiter_raw():
                    yield chunk
            finally:
                await resp.aclose()

        return StreamingResponse(
            body_iter(),
            status_code=resp.status_code,
            headers=_response_headers(resp),
            background=task,
        )

    methods = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
    return Starlette(
        routes=[
            Route("/health", health_endpoint(mlflow_health), methods=["GET"]),
            Route(f"{OPENAI_PREFIX}/models", list_models, methods=["GET"]),
            Route(f"{ANTHROPIC_PREFIX}/v1/models", list_models, methods=["GET"]),
            Route("/{path:path}", forward, methods=methods),
        ]
    )
