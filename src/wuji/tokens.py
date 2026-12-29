# SPDX-License-Identifier: AGPL-3.0-only
"""Agent tokens: the forgejo pattern.

A trusted caller (the rookery) asks wuji for a token, using wuji's admin token,
and hands the token to the agent. The agent sends it on every model call; wuji
forwards only calls that carry a token on this list. Tokens are revoked one at
a time.

The list is a JSON file. Only a SHA-256 hash of each token is stored, so the
file does not hold anything that can be used to call wuji. The token itself is
returned once, when it is created.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import tempfile
import threading
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

TOKEN_PREFIX = "wuji_"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@:-]{0,127}$")


class TokenError(ValueError):
    pass


@dataclass(frozen=True)
class TokenRecord:
    id: str
    name: str
    created_at: str
    hash: str

    def public(self) -> dict[str, str]:
        """What may be shown: everything except the hash."""
        return {"id": self.id, "name": self.name, "created_at": self.created_at}


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class TokenStore:
    """Token list kept in memory and saved to `path` (None: memory only, for tests)."""

    def __init__(self, path: str | Path | None):
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self._by_hash: dict[str, TokenRecord] = {}
        if self.path and self.path.exists():
            raw = json.loads(self.path.read_text() or "{}")
            for item in raw.get("tokens", []):
                rec = TokenRecord(**item)
                self._by_hash[rec.hash] = rec

    def __len__(self) -> int:
        return len(self._by_hash)

    def create(self, name: str) -> tuple[TokenRecord, str]:
        """Issue a token. Returns the record and the token, which is not kept."""
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise TokenError(
                "name must be 1-128 characters: letters, digits and . _ @ : - "
                "(starting with a letter or digit)"
            )
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        rec = TokenRecord(
            id=secrets.token_hex(8),
            name=name,
            created_at=datetime.now(UTC).isoformat(timespec="seconds"),
            hash=_hash(token),
        )
        with self._lock:
            self._by_hash[rec.hash] = rec
            self._save()
        return rec, token

    def check(self, token: str | None) -> TokenRecord | None:
        """The record for a valid token, else None."""
        if not token or not token.startswith(TOKEN_PREFIX):
            return None
        return self._by_hash.get(_hash(token))

    def list(self) -> list[TokenRecord]:
        return sorted(self._by_hash.values(), key=lambda r: (r.created_at, r.id))

    def revoke(self, token_id: str) -> TokenRecord | None:
        with self._lock:
            for h, rec in self._by_hash.items():
                if rec.id == token_id:
                    del self._by_hash[h]
                    self._save()
                    return rec
        return None

    def _save(self) -> None:
        if self.path is None:
            return
        data = {"tokens": [asdict(r) for r in self.list()]}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Write then rename, so a crash never leaves a half-written list.
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".tokens-")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=2)
                f.write("\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

