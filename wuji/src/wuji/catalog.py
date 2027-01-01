# SPDX-License-Identifier: AGPL-3.0-only
"""Ask a provider which models it offers.

  openai     GET {api_base}/models (OpenAI-compatible: Ollama Cloud, OpenAI, ...)
  anthropic  GET {api_base}/models, paginated, with an API key or a Claude subscription
             login (sk-ant-oat..., sent as a bearer token with the OAuth beta header)

A failure returns None, never raises: callers treat "unknown" differently from "empty"
(they keep that connection's endpoints instead of pruning them).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

import httpx

from .config import Connection

log = logging.getLogger("wuji.catalog")

CATALOG_TIMEOUT = httpx.Timeout(30.0)
ANTHROPIC_VERSION = "2023-06-01"
OAUTH_BETA = "oauth-2025-04-20"
MAX_PAGES = 20

Fetcher = Callable[[Connection], Awaitable[list[str] | None]]


def _anthropic_auth(key: str) -> dict[str, str]:
    if key.startswith("sk-ant-oat"):
        return {"authorization": f"Bearer {key}", "anthropic-beta": OAUTH_BETA}
    return {"x-api-key": key}


async def _openai(c: httpx.AsyncClient, conn: Connection) -> list[str]:
    headers = {"authorization": f"Bearer {conn.catalog_key}"} if conn.catalog_key else {}
    r = await c.get(f"{conn.api_base.rstrip('/')}/models", headers=headers)
    r.raise_for_status()
    return [m["id"] for m in r.json()["data"] if isinstance(m.get("id"), str)]


async def _anthropic(c: httpx.AsyncClient, conn: Connection) -> list[str]:
    headers = {"anthropic-version": ANTHROPIC_VERSION, **_anthropic_auth(conn.catalog_key)}
    base = (conn.api_base or "https://api.anthropic.com/v1").rstrip("/")
    out: list[str] = []
    params: dict[str, str | int] = {"limit": 1000}
    for _ in range(MAX_PAGES):
        r = await c.get(f"{base}/models", headers=headers, params=params)
        r.raise_for_status()
        page = r.json()
        out += [m["id"] for m in page.get("data", []) if isinstance(m.get("id"), str)]
        if not page.get("has_more") or not page.get("last_id"):
            break
        params = {"limit": 1000, "after_id": page["last_id"]}
    return out


def available(conn: Connection) -> bool:
    """Whether a catalog can be asked for at all (configured, with what it needs)."""
    if conn.catalog == "none":
        return False
    if conn.catalog == "anthropic":
        return conn.catalog_key is not None
    return bool(conn.api_base)


async def fetch(conn: Connection, client: httpx.AsyncClient | None = None) -> list[str] | None:
    if not available(conn):
        return None
    own = client is None
    c = client or httpx.AsyncClient(timeout=CATALOG_TIMEOUT)
    try:
        models = await (_anthropic(c, conn) if conn.catalog == "anthropic" else _openai(c, conn))
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        # Never log the response body or headers: they could echo the credential.
        detail = f"HTTP {e.response.status_code}" if isinstance(e, httpx.HTTPStatusError) else type(e).__name__
        log.warning("could not list models of connection %s: %s", conn.name, detail)
        return None
    finally:
        if own:
            await c.aclose()
    log.debug("connection %s offers %d models", conn.name, len(models))
    return models
