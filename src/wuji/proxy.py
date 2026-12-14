"""The forwarding proxy.

Forwards agent model calls to the MLflow AI Gateway unchanged, on two routes:

  /gateway/anthropic/...   Anthropic Messages format (Claude Code)
  /gateway/openai/v1/...   OpenAI-compatible passthrough (opencode)

`/gateway/mlflow/v1` is deliberately not exposed: it drops reasoning output (PRAX-8).

wuji adds no provider keys. On the Anthropic route it adds a dummy `x-api-key`
when the caller sent none, which makes MLflow forward the caller's own Claude
login instead of swapping in its stored key.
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

from .tagging import CallLabels, Tagger, caller_for

log = logging.getLogger("wuji.proxy")

ANTHROPIC_PREFIX = "/gateway/anthropic"
OPENAI_PREFIX = "/gateway/openai/v1"
ROUTE_PREFIXES = (ANTHROPIC_PREFIX, OPENAI_PREFIX)

DUMMY_API_KEY = "wuji-passthrough"
CALLER_HEADER = "x-mlflow-gateway-caller"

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


def _request_headers(request: Request, call_id: str) -> tuple[dict[str, str], dict[str, str]]:
    """Headers to forward, and the label tags extracted from the request."""
    out: dict[str, str] = {}
    labels: dict[str, str] = {}
    for key, value in request.headers.items():
        k = key.lower()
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


def _client_product(user_agent: str) -> str | None:
    product = user_agent.split("/")[0].strip()
    return product[:MAX_LABEL_LEN] or None


async def _schedule(tagger: Tagger, call: CallLabels) -> None:
    tagger.schedule(call)


def create_app(
    upstream: httpx.AsyncClient,
    tagger: Tagger | None,
    mlflow_health=None,
) -> Starlette:
    """`upstream` must have base_url set to the MLflow server."""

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

    async def forward(request: Request) -> Response:
        path = request.url.path
        if not any(path == p or path.startswith(p + "/") for p in ROUTE_PREFIXES):
            return JSONResponse({"error": "not found"}, status_code=404)

        call_id = uuid.uuid4().hex
        headers, labels = _request_headers(request, call_id)
        body = await request.body()

        url = httpx.URL(path=path, query=request.url.query.encode())
        upstream_req = upstream.build_request(request.method, url, headers=headers, content=body)
        try:
            resp = await upstream.send(upstream_req, stream=True)
        except httpx.HTTPError as e:
            log.warning("upstream error for %s %s: %r", request.method, path, e)
            return JSONResponse(
                {"error": "upstream unavailable", "detail": type(e).__name__}, status_code=502
            )

        task = None
        model = _model_from_body(body) if request.method == "POST" else None
        if tagger is not None and model and TRACED_PATHS.match(path):
            tags = {"wuji.call_id": call_id, **labels}
            if product := _client_product(request.headers.get("user-agent", "")):
                tags["wuji.client"] = product
            call = CallLabels(call_id=call_id, endpoint=model, tags=tags)
            # async so it runs on the event loop, not in Starlette's threadpool
            task = BackgroundTask(_schedule, tagger, call)

        log.info(
            "%s %s model=%s status=%s call=%s agent=%s run=%s",
            request.method,
            path,
            model,
            resp.status_code,
            call_id,
            labels.get("multica.agent", "-"),
            labels.get("multica.run_id", "-"),
        )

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
            Route("/health", health, methods=["GET"]),
            Route("/{path:path}", forward, methods=methods),
        ]
    )
