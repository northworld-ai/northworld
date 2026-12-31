# SPDX-License-Identifier: AGPL-3.0-only
"""One JSON call to a service's HTTP API (the board, wuji, MLflow), and ApiError, what it raises instead of an
answer."""
import json
import urllib.error
import urllib.request
from contextlib import contextmanager


class ApiError(ValueError):
    """A service answered with an HTTP error (`code` its status), or could not be reached (`code` None)."""
    def __init__(self, text: str, code: int | None = None):
        super().__init__(text)
        self.code = code


def http_error(label: str, e: urllib.error.HTTPError) -> ApiError:
    return ApiError(f"{label}: {e.code} {e.reason}: {e.read()[:500].decode(errors='replace')}", e.code)


@contextmanager
def answers(label: str, url: str):
    """urllib's errors in the block, from the API of `label` at `url`, as ApiError: http_error's text, or
    "<label>: cannot reach <url>: <reason>"."""
    try:
        yield
    except urllib.error.HTTPError as e:
        raise http_error(label, e) from None
    except OSError as e:  # URLError is one
        raise ApiError(f"{label}: cannot reach {url}: {getattr(e, 'reason', e)}") from None


@contextmanager
def gone_is_fine():
    """A revoke answered 404: it is gone already, which is what was asked."""
    try:
        yield
    except ApiError as e:
        if e.code != 404:
            raise


def json_call(label: str, url: str, path: str, method: str = "GET", body=None, headers: dict | None = None,
              timeout: float = 20, answer: dict | None = None):
    """One call to `url` + `path` with a JSON body (or none): the JSON answer (None when empty), else ApiError.
    `answer`, if given, gets the answer's headers, lower-cased."""
    req = urllib.request.Request(
        f"{url}{path}", method=method, data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **(headers or {})})
    with answers(label, url), urllib.request.urlopen(req, timeout=timeout) as r:
        if answer is not None:
            answer.update({k.lower(): v for k, v in r.headers.items()})
        return json.loads(r.read() or b"null")
