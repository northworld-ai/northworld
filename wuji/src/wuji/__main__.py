# SPDX-License-Identifier: AGPL-3.0-only
"""wuji entrypoint.

  wuji serve      sync MLflow's endpoints with the providers' model catalogs, then serve
                  the proxy and keep syncing (default). Two listeners, in one process and
                  sharing one token list: the gateway (proxy.py, which the agents call) on
                  WUJI_HOST:WUJI_PORT, and the token admin API (admin.py, the rookery's)
                  on WUJI_ADMIN_HOST:WUJI_ADMIN_PORT alone
  wuji reconcile  sync once and exit (--dry-run to only print the plan)

Environment:
  WUJI_CONFIG       path to the config file (default: ./wuji.toml)
  WUJI_MLFLOW_URL   MLflow base URL (overrides [mlflow].url); one of them is required
  WUJI_HOST         the gateway's bind address (default 0.0.0.0, i.e. inside the container)
  WUJI_PORT         the gateway's bind port (default 8080)
  WUJI_ADMIN_HOST   the token admin API's bind address, an address or a name (default
                    127.0.0.1). Bind it only where the agents can't connect: Northworld
                    gives it wuji's name on the control network, which no agent is on
  WUJI_ADMIN_PORT   the token admin API's bind port (default 8081; not WUJI_PORT)
  WUJI_LOG_LEVEL    default INFO
  OLLAMA_API_KEY    Ollama Cloud key, written into the `ollama-cloud` connection
  WUJI_ADMIN_TOKEN  secret the rookery uses to issue and revoke agent tokens (required to serve)
  WUJI_TOKEN_FILE   where issued tokens are kept, hashed (default ./tokens.json)
  WUJI_SYNC_INTERVAL  seconds between catalog syncs while serving (overrides
                    [mlflow].sync_interval; 0 = only at startup and on unknown models)
  CLAUDE_CODE_OAUTH_TOKEN  optional: lets wuji list Anthropic's models (catalog_key_env)
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import ipaddress
import logging
import os
import signal
import socket
import sys

import httpx
import uvicorn

from . import config as config_mod
from .admin import create_admin_app
from .mlflow_api import MlflowApi, MlflowError
from .proxy import create_app
from .reconcile import ReconcileError, reconcile
from .sync import Syncer
from .tagging import ExperimentLookup, Tagger
from .tokens import TokenStore

log = logging.getLogger("wuji")

# Model calls can stream for many minutes; only connecting is bounded tightly.
UPSTREAM_TIMEOUT = httpx.Timeout(connect=10.0, read=900.0, write=120.0, pool=30.0)
API_TIMEOUT = httpx.Timeout(60.0)


async def _reconcile_with_retry(cfg, attempts: int = 10, dry_run: bool = False, client=None):
    """Reconcile with retry, then say which MLflow it talked to: wuji matches one
    version's REST shape (mlflow_api.py), so the log answers "which was that".
    `client` (tests) is used instead of a fresh one to the same address."""
    own = client is None
    c = client or httpx.AsyncClient(base_url=cfg.mlflow_url, timeout=API_TIMEOUT)
    try:
        api = MlflowApi(c)
        delay = 1.0
        for i in range(1, attempts + 1):
            try:
                plan = await reconcile(api, cfg, dry_run=dry_run)
            except ReconcileError:
                raise
            except (httpx.HTTPError, OSError, MlflowError) as e:
                # A create that timed out may still have succeeded, so the next attempt
                # can hit "already exists"; re-listing on retry resolves that.
                retryable = not isinstance(e, MlflowError) or e.status >= 500 or (
                    "RESOURCE_ALREADY_EXISTS" in str(e)
                )
                if i == attempts or not retryable:
                    raise
                log.warning("MLflow call failed (%s), retrying in %.0fs", e, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)
            else:
                try:
                    r = await c.get("/version")
                    data = r.json() if r.status_code == 200 else {}
                    version = data.get("version", "unknown") if isinstance(data, dict) else "unknown"
                except (httpx.HTTPError, ValueError):
                    version = "unknown"
                log.info("MLflow at %s: version %s", cfg.mlflow_url, version)
                return plan
    finally:
        if own:
            await c.aclose()


MIN_ADMIN_TOKEN_LEN = 32


def _admin_token() -> str:
    token = os.environ.get("WUJI_ADMIN_TOKEN", "").strip()
    if len(token) < MIN_ADMIN_TOKEN_LEN:
        raise config_mod.ConfigError(
            f"WUJI_ADMIN_TOKEN must be set to a random secret of at least {MIN_ADMIN_TOKEN_LEN} "
            "characters (e.g. `openssl rand -hex 32`)"
        )
    return token


def _token_store() -> TokenStore:
    path = os.environ.get("WUJI_TOKEN_FILE", "tokens.json")
    try:
        store = TokenStore(path)
    except (OSError, ValueError, TypeError) as e:
        raise config_mod.ConfigError(f"cannot read token file {path}: {e}") from e
    log.info("%d agent token(s) loaded from %s", len(store), path)
    return store


class StartError(Exception):
    """A server of `wuji serve` could not start (it could not bind, say); the others stopped."""


class _Server(uvicorn.Server):
    """One of `wuji serve`'s two servers. They share the process, so _serve_all takes the
    signals for both, where uvicorn would give them to whichever server started last."""

    def __init__(self, config: uvicorn.Config, name: str):
        super().__init__(config)
        self.name = name
        self.failed: str | None = None  # why it could not start

    @contextlib.contextmanager
    def capture_signals(self):
        yield

    async def startup(self, sockets=None) -> None:
        # uvicorn exits the process when a server cannot start: when it cannot bind, after
        # shutting down that server's own lifespan. Here that would skip the other server's
        # shutdown, so this one only stops (serve() returns), and _serve_all stops the rest.
        try:
            await super().startup(sockets=sockets)
        except SystemExit as e:
            cause = e.__context__
            where = f"{self.config.host}:{self.config.port}"
            self.failed = (f"cannot listen on {where}: {cause}" if isinstance(cause, OSError)
                           else f"could not start on {where}")
            self.should_exit = True


def _drop_bind_errors(record: logging.LogRecord) -> bool:
    """uvicorn logs a bind's OSError alone, not saying which server; _serve_all says it instead."""
    return not isinstance(record.msg, OSError)


async def _serve_all(servers: list[uvicorn.Server], signals: bool = True) -> None:
    """Run `servers` in this event loop until a signal (SIGINT or SIGTERM) stops them all, or one
    stops by itself (it could not bind, say), which stops the others too. A second SIGINT
    stops them without waiting for open calls, as uvicorn does. Raises StartError, once all
    have stopped, if one could not start."""

    def stop(sig: int) -> None:
        for s in servers:
            if s.should_exit and sig == signal.SIGINT:
                s.force_exit = True
            s.should_exit = True

    loop = asyncio.get_running_loop()
    if signals:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop, sig)
    uvicorn_log = logging.getLogger("uvicorn.error")
    uvicorn_log.addFilter(_drop_bind_errors)
    tasks = [asyncio.ensure_future(s.serve()) for s in servers]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        stop(signal.SIGTERM)
        await asyncio.gather(*tasks)
    finally:
        uvicorn_log.removeFilter(_drop_bind_errors)
        if signals:
            for sig in (signal.SIGINT, signal.SIGTERM):
                loop.remove_signal_handler(sig)
    failed = [f"{s.name} {s.failed}" for s in servers if getattr(s, "failed", None)]
    if failed:
        raise StartError("; ".join(failed))


def _listeners() -> tuple[str, int, str, int]:
    """Where the gateway and the token admin API listen: host, port, admin host, admin port."""
    host = os.environ.get("WUJI_HOST", "0.0.0.0")
    port = int(os.environ.get("WUJI_PORT", "8080"))
    admin_host = os.environ.get("WUJI_ADMIN_HOST", "127.0.0.1")
    admin_port = int(os.environ.get("WUJI_ADMIN_PORT", "8081"))
    if admin_port == port:
        raise config_mod.ConfigError(f"WUJI_ADMIN_PORT must not be WUJI_PORT ({port})")
    if _every_address(admin_host):
        raise config_mod.ConfigError(
            f"WUJI_ADMIN_HOST must name one address, not every one ({admin_host!r}): the token admin API "
            "must not be reachable where agents are")
    return host, port, admin_host, admin_port


def _every_address(host: str) -> bool:
    """Whether binding to `host` would listen on every address: it is empty or `*`, or any address it
    resolves to is the unspecified one, however it is spelt (0, 0.0, 000.000.000.000, ::0, ::ffff:0.0.0.0,
    or a name that resolves to one). A name that doesn't resolve can't be bound at all; binding says so."""
    host = host.strip().strip("[]")
    if host in ("", "*"):
        return True
    try:
        found = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return False
    for *_, addr in found:
        ip = ipaddress.ip_address(addr[0].partition("%")[0])
        if ip.is_unspecified or getattr(ip, "ipv4_mapped", None) and ip.ipv4_mapped.is_unspecified:
            return True
    return False


def _servers(gateway, admin, listen: tuple[str, int, str, int]) -> list[uvicorn.Server]:
    """The gateway's server (it runs the lifespan) and the token admin API's."""
    host, port, admin_host, admin_port = listen
    return [
        _Server(uvicorn.Config(gateway, host=host, port=port, log_level="warning", proxy_headers=False),
                "gateway"),
        _Server(uvicorn.Config(admin, host=admin_host, port=admin_port, log_level="warning",
                               proxy_headers=False, lifespan="off"), "token admin API"),
    ]


def _serve(cfg, plan, tokens: TokenStore, admin_token: str, listen: tuple[str, int, str, int]) -> None:
    upstream = httpx.AsyncClient(base_url=cfg.mlflow_url, timeout=UPSTREAM_TIMEOUT)
    api_client = httpx.AsyncClient(base_url=cfg.mlflow_url, timeout=API_TIMEOUT)
    api = MlflowApi(api_client)
    tagger = Tagger(api, ExperimentLookup(api))
    syncer = Syncer(api, cfg, plan)
    app = create_app(upstream, tagger, mlflow_health=api.health, tokens=tokens, syncer=syncer)
    admin = create_admin_app(tokens, admin_token, mlflow_health=api.health)

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        periodic = asyncio.create_task(syncer.run_forever())
        yield
        periodic.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await periodic
        await tagger.drain()
        await upstream.aclose()
        await api_client.aclose()

    app.router.lifespan_context = lifespan
    servers = _servers(app, admin, listen)
    log.info("gateway on %s:%d, token admin API on %s:%d only", *listen)
    asyncio.run(_serve_all(servers))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wuji")
    parser.add_argument("command", nargs="?", default="serve", choices=["serve", "reconcile"])
    parser.add_argument("--dry-run", action="store_true", help="reconcile: print the plan only")
    parser.add_argument("--config", default=os.environ.get("WUJI_CONFIG", "wuji.toml"))
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=os.environ.get("WUJI_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    cfg = None
    try:
        cfg = config_mod.load(args.config)
        if args.command == "serve":
            # Checked before touching MLflow, so a bad setup fails fast.
            admin_token = _admin_token()
            listen = _listeners()
            tokens = _token_store()
        plan = asyncio.run(_reconcile_with_retry(cfg, dry_run=args.dry_run))
    except (config_mod.ConfigError, ReconcileError) as e:
        log.error("%s", e)
        return 2
    except Exception as e:  # noqa: BLE001
        if cfg is None:
            log.error("could not read %s: %s", args.config, e)
        else:
            log.error("could not configure MLflow at %s: %s", cfg.mlflow_url, e)
        return 1

    if args.command == "reconcile":
        prefix = "would " if args.dry_run else ""
        for a in plan.actions:
            print(f"{prefix}{a}")
        for w in plan.warnings:
            print(f"warning: {w}")
        if not plan.actions:
            print("MLflow already up to date")
        print(f"{len(plan.index)} models{' would be' if args.dry_run else ''} served:")
        for e in plan.index.entries:
            via = f" -> endpoint {e.endpoint}" if e.endpoint != e.name else ""
            what = f"alias for {e.model}" if e.alias else e.connection
            print(f"  {e.name}{via} ({what})")
        return 0

    for w in plan.warnings:
        log.warning("%s", w)
    log.info("serving %d models", len(plan.index))
    try:
        _serve(cfg, plan, tokens, admin_token, listen)
    except StartError as e:
        log.error("%s", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
