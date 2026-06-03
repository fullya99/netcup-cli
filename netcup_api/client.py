"""HTTP client for the netcup SCP REST API.

Generic, registry-driven dispatch (:meth:`NetcupClient.call`) guarantees every
endpoint in the OpenAPI spec is reachable. Thin high-level helpers add
ergonomics for the daily-driver operations but all route through the same code.
"""

from __future__ import annotations

from typing import Any

import httpx

from . import config
from .auth import TokenManager
from .spec import Endpoint, Spec, load


class NetcupAPIError(RuntimeError):
    def __init__(self, status: int, method: str, url: str, body: Any):
        self.status = status
        self.method = method
        self.url = url
        self.body = body
        detail = body if isinstance(body, str) else _short(body)
        super().__init__(f"HTTP {status} on {method} {url}: {detail}")


def _short(body: Any) -> str:
    import json
    try:
        return json.dumps(body)[:600]
    except Exception:  # noqa: BLE001
        return str(body)[:600]


class NetcupClient:
    def __init__(self, auth: TokenManager | None = None, spec: Spec | None = None,
                 timeout: float = 60.0) -> None:
        self.auth = auth or TokenManager()
        self.spec = spec or load()
        self._timeout = timeout

    # -- core request -------------------------------------------------------
    def request(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, Any] | None = None,
        body: Any = None,
        content_type: str | None = None,
        _retry: bool = True,
    ) -> Any:
        url = config.API_BASE + path
        method = method.upper()
        headers = {
            "Authorization": f"Bearer {self.auth.access_token()}",
            "Accept": "application/json",
        }
        kwargs: dict[str, Any] = {"headers": headers}

        if body is not None:
            ct = content_type or (
                "application/merge-patch+json" if method == "PATCH" else "application/json"
            )
            headers["Content-Type"] = ct
            kwargs["content"] = _encode_body(body)

        if query:
            kwargs["params"] = _clean_query(query)

        with httpx.Client(timeout=self._timeout) as c:
            r = c.request(method, url, **kwargs)

        if r.status_code == 401 and _retry and self.auth.is_authenticated():
            # Access token may have expired mid-flight — force a refresh once.
            self.auth.access_token(force_refresh=True)
            return self.request(
                method, path, query=query, body=body,
                content_type=content_type, _retry=False,
            )

        if r.status_code >= 400:
            raise NetcupAPIError(r.status_code, method, url, _parse(r))
        return _parse(r)

    # -- registry-driven dispatch (covers ALL endpoints) --------------------
    def call(
        self,
        operation_id: str,
        *,
        path_params: dict[str, Any] | None = None,
        query: dict[str, Any] | None = None,
        body: Any = None,
    ) -> Any:
        ep: Endpoint = self.spec.get(operation_id)
        path_params = dict(path_params or {})
        self._autofill(ep, path_params)
        resolved = ep.fill_path(path_params)
        return self.request(
            ep.method, resolved, query=query, body=body,
            content_type=ep.request_content_type,
        )

    def _autofill(self, ep: Endpoint, path_params: dict[str, Any]) -> None:
        """Inject the SCP userId automatically when an endpoint needs it."""
        if any(p.name == "userId" for p in ep.path_params) and not path_params.get("userId"):
            path_params["userId"] = self.user_id()

    # -- identity -----------------------------------------------------------
    def user_id(self) -> str:
        return self.auth.fetch_user_id()

    def whoami(self) -> dict:
        return self.auth.userinfo()

    # -- unauthenticated helpers -------------------------------------------
    def ping(self) -> str:
        with httpx.Client(timeout=self._timeout) as c:
            return c.get(config.API_BASE + config.PING_PATH).text

    def maintenance(self) -> Any:
        return self.request("GET", "/api/v1/maintenance")

    # -- high-level ergonomics (all route through .request/.call) ----------
    def list_servers(self, **filters: Any) -> Any:
        return self.request("GET", "/api/v1/servers", query=filters)

    def get_server(self, server_id: str) -> Any:
        return self.request("GET", f"/api/v1/servers/{server_id}")

    def set_server_state(self, server_id: str, state: str) -> Any:
        return self.request(
            "PATCH", f"/api/v1/servers/{server_id}", body={"state": state}
        )

    def patch_server(self, server_id: str, attribute: dict[str, Any]) -> Any:
        return self.request("PATCH", f"/api/v1/servers/{server_id}", body=attribute)

    def server_logs(self, server_id: str) -> Any:
        return self.request("GET", f"/api/v1/servers/{server_id}/logs")

    # snapshots
    def list_snapshots(self, server_id: str) -> Any:
        return self.request("GET", f"/api/v1/servers/{server_id}/snapshots")

    def create_snapshot(self, server_id: str, name: str, **kw: Any) -> Any:
        return self.request(
            "POST", f"/api/v1/servers/{server_id}/snapshots",
            body={"name": name, **{k: v for k, v in kw.items() if v is not None}},
        )

    def delete_snapshot(self, server_id: str, name: str) -> Any:
        return self.request("DELETE", f"/api/v1/servers/{server_id}/snapshots/{name}")

    def revert_snapshot(self, server_id: str, name: str) -> Any:
        return self.request("POST", f"/api/v1/servers/{server_id}/snapshots/{name}/revert")

    # rdns
    def get_rdns(self, ip: str, v6: bool = False) -> Any:
        return self.request("GET", f"/api/v1/rdns/{'ipv6' if v6 else 'ipv4'}/{ip}")

    def set_rdns(self, ip: str, rdns: str, v6: bool = False) -> Any:
        return self.request(
            "POST", f"/api/v1/rdns/{'ipv6' if v6 else 'ipv4'}",
            body={"ip": ip, "rdns": rdns},
        )

    def delete_rdns(self, ip: str, v6: bool = False) -> Any:
        return self.request("DELETE", f"/api/v1/rdns/{'ipv6' if v6 else 'ipv4'}/{ip}")

    # ssh keys
    def list_ssh_keys(self) -> Any:
        return self.request("GET", f"/api/v1/users/{self.user_id()}/ssh-keys")

    def add_ssh_key(self, name: str, key: str) -> Any:
        return self.request(
            "POST", f"/api/v1/users/{self.user_id()}/ssh-keys",
            body={"name": name, "key": key},
        )

    def delete_ssh_key(self, key_id: int) -> Any:
        return self.request("DELETE", f"/api/v1/users/{self.user_id()}/ssh-keys/{key_id}")

    # firewall
    def list_firewall_policies(self) -> Any:
        return self.request("GET", f"/api/v1/users/{self.user_id()}/firewall-policies")

    # tasks
    def list_tasks(self, **filters: Any) -> Any:
        return self.request("GET", "/api/v1/tasks", query=filters)

    def get_task(self, uuid: str) -> Any:
        return self.request("GET", f"/api/v1/tasks/{uuid}")

    def cancel_task(self, uuid: str) -> Any:
        return self.request("PUT", f"/api/v1/tasks/{uuid}:cancel")

    # metrics
    def metrics(self, server_id: str, kind: str, **q: Any) -> Any:
        return self.request("GET", f"/api/v1/servers/{server_id}/metrics/{kind}", query=q)

    # interfaces
    def list_interfaces(self, server_id: str) -> Any:
        return self.request("GET", f"/api/v1/servers/{server_id}/interfaces")

    # disks
    def list_disks(self, server_id: str) -> Any:
        return self.request("GET", f"/api/v1/servers/{server_id}/disks")

    # images
    def list_user_images(self) -> Any:
        return self.request("GET", f"/api/v1/users/{self.user_id()}/images")

    def list_image_flavours(self, server_id: str) -> Any:
        return self.request("GET", f"/api/v1/servers/{server_id}/imageflavours")

    # iso
    def list_isos(self) -> Any:
        return self.request("GET", f"/api/v1/users/{self.user_id()}/isos")

    def get_attached_iso(self, server_id: str) -> Any:
        return self.request("GET", f"/api/v1/servers/{server_id}/iso")

    def list_server_isoimages(self, server_id: str) -> Any:
        return self.request("GET", f"/api/v1/servers/{server_id}/isoimages")


# -- helpers ---------------------------------------------------------------
def _encode_body(body: Any) -> bytes:
    import json
    if isinstance(body, (bytes, bytearray)):
        return bytes(body)
    if isinstance(body, str):
        return body.encode()
    return json.dumps(body).encode()


def _clean_query(q: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in q.items() if v is not None}


def _parse(r: httpx.Response) -> Any:
    if r.status_code == 204 or not r.content:
        return None
    ctype = r.headers.get("content-type", "")
    if "json" in ctype:
        try:
            return r.json()
        except ValueError:
            return r.text
    return r.text
