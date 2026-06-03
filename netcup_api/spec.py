"""OpenAPI-driven endpoint registry.

This module is the single source of truth for *every* endpoint the CLI and the
MCP server expose. Nothing is hand-listed: the registry is parsed from the
bundled ``openapi.json``. When netcup ships new endpoints, refreshing the spec
(``netcup spec update``) makes them available automatically — no code changes.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx

from . import config

HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")
_PATH_PARAM_RE = re.compile(r"\{([^}]+)\}")


@dataclass(frozen=True)
class Param:
    name: str
    location: str  # "path" | "query"
    required: bool
    type: str
    description: str = ""
    enum: tuple[str, ...] | None = None


@dataclass
class Endpoint:
    operation_id: str
    method: str  # upper-case
    path: str  # e.g. /api/v1/servers/{serverId}
    tag: str
    summary: str
    description: str
    params: list[Param] = field(default_factory=list)
    request_content_type: str | None = None
    request_schema: dict[str, Any] | None = None

    @property
    def path_params(self) -> list[Param]:
        return [p for p in self.params if p.location == "path"]

    @property
    def query_params(self) -> list[Param]:
        return [p for p in self.params if p.location == "query"]

    @property
    def has_body(self) -> bool:
        return self.request_content_type is not None

    def fill_path(self, values: dict[str, Any]) -> str:
        missing = [p.name for p in self.path_params if p.name not in values or values[p.name] in (None, "")]
        if missing:
            raise ValueError(f"missing path parameter(s): {', '.join(missing)}")
        def repl(m: re.Match) -> str:
            return str(values[m.group(1)])
        return _PATH_PARAM_RE.sub(repl, self.path)


def _make_operation_id(method: str, path: str) -> str:
    """Deterministic, unique, human-friendly handle for an endpoint.

    e.g. GET /api/v1/servers/{serverId}/snapshots -> get-servers-by-serverId-snapshots
         POST .../snapshots:dryrun               -> post-...-snapshots-dryrun
    """
    p = path
    for pre in ("/api/v1/", "/api/"):
        if p.startswith(pre):
            p = p[len(pre):]
            break
    parts: list[str] = []
    for seg in p.strip("/").split("/"):
        if not seg:
            continue
        action = None
        if ":" in seg:
            seg, action = seg.split(":", 1)
        if seg.startswith("{") and seg.endswith("}"):
            parts.append("by-" + seg[1:-1])
        elif seg:
            parts.append(seg)
        if action:
            parts.append(action)
    base = "-".join(parts) or "root"
    return f"{method.lower()}-{base}"


def _resolve_ref(doc: dict, ref: str) -> dict:
    node: Any = doc
    for piece in ref.lstrip("#/").split("/"):
        node = node.get(piece, {})
    return node if isinstance(node, dict) else {}


def _param_type(schema: dict) -> str:
    t = schema.get("type", "string")
    if t == "array":
        return f"array[{schema.get('items', {}).get('type', 'string')}]"
    return t


class Spec:
    def __init__(self, doc: dict[str, Any]):
        self.doc = doc
        self.info: dict = doc.get("info", {})
        self.version: str = self.info.get("version", "unknown")
        self.endpoints: list[Endpoint] = []
        self.by_id: dict[str, Endpoint] = {}
        self._parse()

    # -- parsing ------------------------------------------------------------
    def _parse(self) -> None:
        seen: dict[str, int] = {}
        for path, item in self.doc.get("paths", {}).items():
            shared_params = item.get("parameters", [])
            for method, op in item.items():
                if method.lower() not in HTTP_METHODS or not isinstance(op, dict):
                    continue
                op_id = _make_operation_id(method, path)
                if op_id in seen:
                    seen[op_id] += 1
                    op_id = f"{op_id}-{seen[op_id]}"
                else:
                    seen[op_id] = 0

                params = self._parse_params(shared_params + op.get("parameters", []))
                ctype, rschema = self._parse_body(op.get("requestBody"))
                self._add(
                    Endpoint(
                        operation_id=op_id,
                        method=method.upper(),
                        path=path,
                        tag=(op.get("tags") or ["Misc"])[0],
                        summary=op.get("summary", ""),
                        description=op.get("description", ""),
                        params=params,
                        request_content_type=ctype,
                        request_schema=rschema,
                    )
                )

    def _parse_params(self, raw: list[dict]) -> list[Param]:
        out: list[Param] = []
        for p in raw:
            if "$ref" in p:
                p = _resolve_ref(self.doc, p["$ref"])
            loc = p.get("in")
            if loc not in ("path", "query"):
                continue
            sch = p.get("schema", {})
            out.append(
                Param(
                    name=p["name"],
                    location=loc,
                    required=bool(p.get("required", loc == "path")),
                    type=_param_type(sch),
                    description=p.get("description", ""),
                    enum=tuple(sch.get("enum")) if sch.get("enum") else None,
                )
            )
        return out

    def _parse_body(self, rb: Any) -> tuple[str | None, dict | None]:
        if not rb or not isinstance(rb, dict):
            return None, None
        content = rb.get("content") or {}
        if not content:
            return None, None
        # Prefer JSON-ish content types for the canonical representation.
        for preferred in ("application/merge-patch+json", "application/json"):
            if preferred in content:
                return preferred, content[preferred].get("schema")
        ctype = next(iter(content))
        return ctype, content[ctype].get("schema")

    def _add(self, ep: Endpoint) -> None:
        self.endpoints.append(ep)
        self.by_id[ep.operation_id] = ep

    # -- lookups ------------------------------------------------------------
    def get(self, operation_id: str) -> Endpoint:
        try:
            return self.by_id[operation_id]
        except KeyError:
            raise KeyError(f"unknown operation '{operation_id}' (try `netcup endpoints`)")

    def find(self, query: str = "", tag: str | None = None) -> list[Endpoint]:
        q = query.lower()
        out = []
        for ep in self.endpoints:
            if tag and ep.tag.lower() != tag.lower():
                continue
            hay = f"{ep.operation_id} {ep.method} {ep.path} {ep.summary} {ep.tag}".lower()
            if q in hay:
                out.append(ep)
        return out

    def tags(self) -> list[str]:
        return sorted({ep.tag for ep in self.endpoints})

    def schema_for(self, ref_or_schema: Any) -> dict:
        if isinstance(ref_or_schema, dict) and "$ref" in ref_or_schema:
            return _resolve_ref(self.doc, ref_or_schema["$ref"])
        return ref_or_schema or {}


# -- loading ----------------------------------------------------------------
def _load_doc() -> dict:
    candidates = []
    if config.SPEC_OVERRIDE:
        candidates.append(Path(config.SPEC_OVERRIDE))
    candidates.append(config.CACHED_SPEC)
    candidates.append(config.BUNDLED_SPEC)
    for path in candidates:
        try:
            if path.is_file():
                return json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
    raise FileNotFoundError("no OpenAPI spec found; run `netcup spec update`")


@lru_cache(maxsize=1)
def load() -> Spec:
    return Spec(_load_doc())


def update(timeout: float = 30.0) -> Spec:
    """Download the latest spec from the live API into the config dir."""
    with httpx.Client(timeout=timeout) as c:
        r = c.get(config.OPENAPI_URL, headers={"Accept": "application/json"})
    r.raise_for_status()
    doc = r.json()
    config.ensure_config_dir()
    config.CACHED_SPEC.write_text(json.dumps(doc, indent=2))
    load.cache_clear()
    return load()
