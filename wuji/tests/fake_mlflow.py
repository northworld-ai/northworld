# SPDX-License-Identifier: AGPL-3.0-only
"""An in-memory fake of the parts of MLflow 3.17's gateway REST API wuji uses."""

from __future__ import annotations

import itertools
import json
import re

import httpx

ENDPOINT_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")  # what MLflow 3.17 enforces


class FakeMlflow:
    def __init__(self):
        self.ids = itertools.count(1)
        self.secrets: dict[str, dict] = {}
        self.models: dict[str, dict] = {}
        self.endpoints: dict[str, dict] = {}
        self.writes: list[str] = []

    def _mapping(self, md_id):
        md = self.models[md_id]
        return {"model_definition_id": md_id, "model_definition": md, "linkage_type": "PRIMARY"}

    def handler(self, request: httpx.Request) -> httpx.Response:
        p = request.url.path.removeprefix("/api/3.0/mlflow/gateway/")
        body = json.loads(request.content) if request.content else {}
        if request.method != "GET":
            self.writes.append(p)
        if p == "/version":  # MLflow's own version endpoint, outside the gateway prefix
            return httpx.Response(200, json={"version": "3.17.0"})
        if p == "secrets/list":
            return httpx.Response(200, json={"secrets": list(self.secrets.values())})
        if p == "secrets/create":
            sid = f"s-{next(self.ids)}"
            self.secrets[sid] = {
                "secret_id": sid,
                "secret_name": body["secret_name"],
                "provider": body["provider"],
                "auth_config": body.get("auth_config", {}),
                "_value": body["secret_value"],
            }
            return httpx.Response(200, json={"secret": self.secrets[sid]})
        if p == "secrets/update":
            s = self.secrets[body["secret_id"]]
            if "secret_value" in body:
                s["_value"] = body["secret_value"]
            if "auth_config" in body:
                s["auth_config"] = body["auth_config"]
            return httpx.Response(200, json={"secret": s})
        if p == "model-definitions/list":
            return httpx.Response(200, json={"model_definitions": list(self.models.values())})
        if p in ("model-definitions/create", "model-definitions/update"):
            if p.endswith("create") and any(m["name"] == body["name"] for m in self.models.values()):
                return httpx.Response(400, json={"error_code": "RESOURCE_ALREADY_EXISTS"})
            mid = body.get("model_definition_id") or f"d-{next(self.ids)}"
            md = self.models.get(mid, {"model_definition_id": mid, "name": body.get("name")})
            md.update({k: body[k] for k in ("secret_id", "provider", "model_name")})
            md["secret_name"] = self.secrets[body["secret_id"]]["secret_name"]
            self.models[mid] = md
            return httpx.Response(200, json={"model_definition": md})
        if p == "model-definitions/delete":
            mid = body["model_definition_id"]
            if any(mid in e["_md"] for e in self.endpoints.values()):
                return httpx.Response(500, json={"error_code": "INVALID_STATE"})
            del self.models[mid]
            return httpx.Response(200, json={})
        if p == "endpoints/list":
            for e in self.endpoints.values():
                e["model_mappings"] = [self._mapping(m) for m in e["_md"]]
            return httpx.Response(200, json={"endpoints": list(self.endpoints.values())})
        if p == "endpoints/create":
            if not ENDPOINT_NAME.match(body["name"]):
                return httpx.Response(400, json={"error_code": "INVALID_PARAMETER_VALUE"})
            if any(e["name"] == body["name"] for e in self.endpoints.values()):
                return httpx.Response(400, json={"error_code": "BAD_REQUEST", "message": "UNIQUE"})
            eid = f"e-{next(self.ids)}"
            self.endpoints[eid] = {
                "endpoint_id": eid,
                "name": body["name"],
                "_md": [c["model_definition_id"] for c in body["model_configs"]],
                "experiment_id": str(next(self.ids)),
                "usage_tracking": body.get("usage_tracking", True),
            }
            return httpx.Response(200, json={"endpoint": self.endpoints[eid]})
        if p == "endpoints/update":
            e = self.endpoints[body["endpoint_id"]]
            e["_md"] = [c["model_definition_id"] for c in body["model_configs"]]
            e["usage_tracking"] = body.get("usage_tracking", e["usage_tracking"])
            return httpx.Response(200, json={"endpoint": e})
        if p == "endpoints/delete":
            del self.endpoints[body["endpoint_id"]]
            return httpx.Response(200, json={})
        return httpx.Response(404, json={"error": p})

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url="http://mlflow", transport=httpx.MockTransport(self.handler))

    # --- helpers for tests ------------------------------------------------------

    def summary(self) -> dict[str, tuple[str, str]]:
        """endpoint -> (model, connection)"""
        out = {}
        for e in self.endpoints.values():
            (md_id,) = e["_md"]
            md = self.models[md_id]
            out[e["name"]] = (md["model_name"], md["secret_name"])
        return out

    def add_secret(self, name, provider):
        sid = f"s-{next(self.ids)}"
        self.secrets[sid] = {"secret_id": sid, "secret_name": name, "provider": provider,
                             "auth_config": {}, "_value": {"api_key": "old"}}
        return sid

    def add_endpoint(self, name, def_name, model, secret_name):
        """An endpoint made by someone else, not by wuji."""
        sid = next(s["secret_id"] for s in self.secrets.values() if s["secret_name"] == secret_name)
        mid = f"d-{next(self.ids)}"
        self.models[mid] = {"model_definition_id": mid, "name": def_name, "secret_id": sid,
                            "provider": self.secrets[sid]["provider"], "model_name": model,
                            "secret_name": secret_name}
        eid = f"e-{next(self.ids)}"
        self.endpoints[eid] = {"endpoint_id": eid, "name": name, "_md": [mid],
                               "experiment_id": str(next(self.ids)), "usage_tracking": True}
        return eid
