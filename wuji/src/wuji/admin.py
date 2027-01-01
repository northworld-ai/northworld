# SPDX-License-Identifier: AGPL-3.0-only
"""The token admin API, for the rookery (needs `Authorization: Bearer <admin token>`):

  POST   /tokens          {"name": "<agent>"} -> {"id", "name", "created_at", "token"}
  GET    /tokens          list (no token values)
  DELETE /tokens/{id}     revoke
  GET    /health          as on the gateway (proxy.py)

It is an app of its own, not a route of the gateway's (proxy.py), so it can have a
listener of its own: `wuji serve` binds it to WUJI_ADMIN_HOST alone (in Northworld, wuji's
address on the control network, which the agents are not on), and the gateway, which
the agents call, has no /tokens at all. Both apps share one TokenStore, so a token issued
here works on the gateway at once.
"""

from __future__ import annotations

import hmac
import logging

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .proxy import _bearer, _unauthorized, health_endpoint
from .tokens import TokenError, TokenStore

log = logging.getLogger("wuji.admin")


def create_admin_app(tokens: TokenStore, admin_token: str | None, mlflow_health=None) -> Starlette:
    """Without `admin_token` every /tokens call answers 404 (the API is off)."""

    def is_admin(request: Request) -> bool:
        given = _bearer(request.headers.get("authorization"))
        return bool(admin_token and given) and hmac.compare_digest(
            given.encode(), admin_token.encode()
        )

    def admin_guard(request: Request) -> Response | None:
        if not admin_token:
            return JSONResponse({"error": "token admin API is disabled"}, status_code=404)
        if not is_admin(request):
            return _unauthorized("admin token required")
        return None

    async def tokens_collection(request: Request) -> Response:
        if denied := admin_guard(request):
            return denied
        if request.method == "GET":
            return JSONResponse({"tokens": [r.public() for r in tokens.list()]})
        try:
            payload = await request.json()
        except ValueError:
            payload = None
        name = payload.get("name") if isinstance(payload, dict) else None
        try:
            rec, token = tokens.create(name)
        except TokenError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        log.info("token issued id=%s name=%s", rec.id, rec.name)
        return JSONResponse({**rec.public(), "token": token}, status_code=201)

    async def token_item(request: Request) -> Response:
        if denied := admin_guard(request):
            return denied
        rec = tokens.revoke(request.path_params["token_id"])
        if rec is None:
            return JSONResponse({"error": "no such token"}, status_code=404)
        log.info("token revoked id=%s name=%s", rec.id, rec.name)
        return JSONResponse({**rec.public(), "revoked": True})

    return Starlette(
        routes=[
            Route("/health", health_endpoint(mlflow_health), methods=["GET"]),
            Route("/tokens", tokens_collection, methods=["GET", "POST"]),
            Route("/tokens/{token_id}", token_item, methods=["DELETE"]),
        ]
    )
