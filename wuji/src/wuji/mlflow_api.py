# SPDX-License-Identifier: AGPL-3.0-only
"""Thin client for the parts of MLflow's REST API that wuji uses.

Paths and payloads match MLflow 3.17 (`mlflow/store/tracking/gateway/rest_mixin.py`
and the gateway UI). Gateway "connections" are called "secrets" in the API.
"""

from __future__ import annotations

from typing import Any

import httpx

GATEWAY = "/api/3.0/mlflow/gateway"


class MlflowError(RuntimeError):
    def __init__(self, method: str, path: str, status: int, body: str):
        super().__init__(f"{method} {path} -> {status}: {body[:500]}")
        self.status = status


class MlflowApi:
    def __init__(self, client: httpx.AsyncClient):
        self._c = client

    async def _call(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        r = await self._c.request(method, path, **kw)
        if r.status_code >= 400:
            raise MlflowError(method, path, r.status_code, r.text)
        return r.json() if r.content else {}

    # --- health ---------------------------------------------------------------

    async def health(self) -> bool:
        r = await self._c.get("/health")
        return r.status_code == 200

    # --- connections (secrets) -------------------------------------------------

    async def list_secrets(self) -> list[dict[str, Any]]:
        return (await self._call("GET", f"{GATEWAY}/secrets/list")).get("secrets", [])

    async def create_secret(
        self, name: str, provider: str, api_key: str, api_base: str | None
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "secret_name": name,
            "provider": provider,
            "secret_value": {"api_key": api_key},
            "created_by": "wuji",
        }
        if api_base:
            body["auth_config"] = {"api_base": api_base}
        return (await self._call("POST", f"{GATEWAY}/secrets/create", json=body))["secret"]

    async def update_secret(
        self, secret_id: str, api_key: str | None, api_base: str | None
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"secret_id": secret_id, "updated_by": "wuji"}
        if api_key is not None:
            body["secret_value"] = {"api_key": api_key}
        if api_base:
            body["auth_config"] = {"api_base": api_base}
        return (await self._call("POST", f"{GATEWAY}/secrets/update", json=body))["secret"]

    # --- model definitions ----------------------------------------------------

    async def list_model_definitions(self) -> list[dict[str, Any]]:
        r = await self._call("GET", f"{GATEWAY}/model-definitions/list")
        return r.get("model_definitions", [])

    async def create_model_definition(
        self, name: str, secret_id: str, provider: str, model_name: str
    ) -> dict[str, Any]:
        body = {
            "name": name,
            "secret_id": secret_id,
            "provider": provider,
            "model_name": model_name,
            "created_by": "wuji",
        }
        r = await self._call("POST", f"{GATEWAY}/model-definitions/create", json=body)
        return r["model_definition"]

    async def update_model_definition(
        self, model_definition_id: str, secret_id: str, provider: str, model_name: str
    ) -> dict[str, Any]:
        body = {
            "model_definition_id": model_definition_id,
            "secret_id": secret_id,
            "provider": provider,
            "model_name": model_name,
            "updated_by": "wuji",
        }
        r = await self._call("POST", f"{GATEWAY}/model-definitions/update", json=body)
        return r["model_definition"]

    async def delete_model_definition(self, model_definition_id: str) -> None:
        # Fails (INVALID_STATE) while an endpoint still uses it.
        await self._call(
            "DELETE",
            f"{GATEWAY}/model-definitions/delete",
            json={"model_definition_id": model_definition_id},
        )

    # --- endpoints ------------------------------------------------------------

    async def list_endpoints(self) -> list[dict[str, Any]]:
        return (await self._call("GET", f"{GATEWAY}/endpoints/list")).get("endpoints", [])

    @staticmethod
    def _primary(model_definition_id: str) -> list[dict[str, Any]]:
        return [
            {"model_definition_id": model_definition_id, "linkage_type": "PRIMARY", "weight": 100}
        ]

    async def create_endpoint(self, name: str, model_definition_id: str) -> dict[str, Any]:
        body = {
            "name": name,
            "model_configs": self._primary(model_definition_id),
            "usage_tracking": True,
            "created_by": "wuji",
        }
        return (await self._call("POST", f"{GATEWAY}/endpoints/create", json=body))["endpoint"]

    async def update_endpoint(self, endpoint_id: str, model_definition_id: str) -> dict[str, Any]:
        body = {
            "endpoint_id": endpoint_id,
            "model_configs": self._primary(model_definition_id),
            "usage_tracking": True,
            "updated_by": "wuji",
        }
        return (await self._call("POST", f"{GATEWAY}/endpoints/update", json=body))["endpoint"]

    async def delete_endpoint(self, endpoint_id: str) -> None:
        await self._call("DELETE", f"{GATEWAY}/endpoints/delete", json={"endpoint_id": endpoint_id})

    # --- traces ---------------------------------------------------------------

    async def search_traces(
        self, experiment_ids: list[str], filter_string: str, max_results: int = 5
    ) -> list[dict[str, Any]]:
        body = {
            "locations": [
                {"type": "MLFLOW_EXPERIMENT", "mlflow_experiment": {"experiment_id": e}}
                for e in experiment_ids
            ],
            "filter": filter_string,
            "max_results": max_results,
        }
        return (await self._call("POST", "/api/3.0/mlflow/traces/search", json=body)).get(
            "traces", []
        )

    async def set_trace_tag(self, trace_id: str, key: str, value: str) -> None:
        await self._call(
            "PATCH",
            f"/api/2.0/mlflow/traces/{trace_id}/tags",
            json={"key": key, "value": value},
        )
