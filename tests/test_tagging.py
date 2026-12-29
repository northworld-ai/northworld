# SPDX-License-Identifier: AGPL-3.0-only
import json

import httpx

from wuji.mlflow_api import MlflowApi
from wuji.tagging import CallLabels, ExperimentLookup, Tagger


def fake_api(found_after: int):
    state = {"searches": 0, "tags": [], "filters": []}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/endpoints/list"):
            return httpx.Response(
                200,
                json={"endpoints": [
                    {"name": "praxis-xl", "experiment_id": "19", "usage_tracking": True},
                    {"name": "untracked", "experiment_id": "20", "usage_tracking": False},
                ]},
            )
        if request.url.path == "/api/3.0/mlflow/traces/search":
            state["searches"] += 1
            body = json.loads(request.content)
            state["filters"].append(body["filter"])
            assert body["locations"][0]["mlflow_experiment"]["experiment_id"] == "19"
            traces = [{"trace_id": "tr-1"}] if state["searches"] >= found_after else []
            return httpx.Response(200, json={"traces": traces})
        if request.method == "PATCH":
            state["tags"].append((request.url.path, json.loads(request.content)))
            return httpx.Response(200, json={})
        return httpx.Response(404)

    client = httpx.AsyncClient(base_url="http://mlflow", transport=httpx.MockTransport(handler))
    return MlflowApi(client), state


LABELS = CallLabels(
    call_id="abc123",
    endpoint="praxis-xl",
    tags={"multica.agent": "bernard-north", "multica.run_id": "r1"},
)


async def test_tags_trace_once_it_appears():
    api, state = fake_api(found_after=3)
    tagger = Tagger(api, ExperimentLookup(api))
    assert await tagger.tag(LABELS, delays=(0, 0, 0, 0)) is True
    assert state["searches"] == 3
    assert state["filters"][0] == "metadata.`mlflow.gateway.caller` = 'wuji/abc123'"
    assert state["tags"] == [
        ("/api/2.0/mlflow/traces/tr-1/tags", {"key": "multica.agent", "value": "bernard-north"}),
        ("/api/2.0/mlflow/traces/tr-1/tags", {"key": "multica.run_id", "value": "r1"}),
    ]


async def test_gives_up_quietly():
    api, state = fake_api(found_after=99)
    tagger = Tagger(api, ExperimentLookup(api))
    assert await tagger.tag(LABELS, delays=(0, 0)) is False
    assert state["tags"] == []


async def test_untracked_endpoint_is_skipped():
    api, state = fake_api(found_after=1)
    tagger = Tagger(api, ExperimentLookup(api))
    labels = CallLabels(call_id="x", endpoint="untracked", tags={"a": "b"})
    assert await tagger.tag(labels, delays=(0,)) is False
    assert state["searches"] == 0
