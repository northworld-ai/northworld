# SPDX-License-Identifier: AGPL-3.0-only
import httpx

from wuji import catalog
from wuji.config import Connection


def conn(**kw):
    base = dict(name="c", provider="ollama", api_base="https://ollama.com/v1", api_key=None,
                api_key_source="-")
    return Connection(**{**base, **kw})


def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_openai_catalog():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"object": "list", "data": [
            {"id": "glm-5.3", "object": "model"}, {"id": "gpt-oss:20b"}, {"no": "id"}]})

    async with client(handler) as c:
        assert await catalog.fetch(conn(catalog_key="k"), c) == ["glm-5.3", "gpt-oss:20b"]
    assert str(seen[0].url) == "https://ollama.com/v1/models"
    assert seen[0].headers["authorization"] == "Bearer k"


async def test_openai_catalog_without_key_sends_no_auth():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"data": []})

    async with client(handler) as c:
        assert await catalog.fetch(conn(), c) == []
    assert "authorization" not in seen[0].headers


async def test_anthropic_catalog_pages_and_oauth_login():
    seen = []

    def handler(request):
        seen.append(request)
        if "after_id" not in request.url.params:
            return httpx.Response(200, json={"data": [{"id": "claude-opus-5-5"}],
                                             "has_more": True, "last_id": "claude-opus-5-5"})
        return httpx.Response(200, json={"data": [{"id": "claude-haiku-5-5"}], "has_more": False})

    c_ = conn(provider="anthropic", api_base="https://api.anthropic.com/v1", catalog="anthropic",
              catalog_key="sk-ant-oat01-login")
    async with client(handler) as c:
        assert await catalog.fetch(c_, c) == ["claude-opus-5-5", "claude-haiku-5-5"]
    h = seen[0].headers
    assert h["authorization"] == "Bearer sk-ant-oat01-login" and h["anthropic-beta"] == catalog.OAUTH_BETA
    assert h["anthropic-version"] == catalog.ANTHROPIC_VERSION and "x-api-key" not in h
    assert seen[1].url.params["after_id"] == "claude-opus-5-5"


async def test_anthropic_api_key_uses_x_api_key():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"data": [], "has_more": False})

    c_ = conn(provider="anthropic", catalog="anthropic", catalog_key="sk-ant-api03-key")
    async with client(handler) as c:
        await catalog.fetch(c_, c)
    assert seen[0].headers["x-api-key"] == "sk-ant-api03-key" and "authorization" not in seen[0].headers


async def test_unavailable_or_failing_catalog_is_none(caplog):
    # no credential for Anthropic, or catalog = "none": not even asked
    def boom(request):
        raise AssertionError("must not be called")

    async with client(boom) as c:
        assert await catalog.fetch(conn(provider="anthropic", catalog="anthropic"), c) is None
        assert await catalog.fetch(conn(catalog="none"), c) is None

    async with client(lambda r: httpx.Response(401, text="bad key sk-secret")) as c:
        assert await catalog.fetch(conn(catalog_key="sk-secret"), c) is None
    async with client(lambda r: httpx.Response(200, text="not json")) as c:
        assert await catalog.fetch(conn(), c) is None
    assert "HTTP 401" in caplog.text and "sk-secret" not in caplog.text
