"""
Single Data Layer (SDL) — Executable MCP JSON-RPC 2.0 Server (PoC)
Author: David Sanz

Exposes the Governed Query Path over Model Context Protocol (MCP) JSON-RPC 2.0:
- resources/list & resources/read ('ontology://catalog', 'ontology://standards')
- tools/list & tools/call ('sdl_query_objects', 'sdl_check_freshness')
- v2.8.0 (declared in tools[]/resources[]; served on list page 2, cursor 'sdl-v2.8.0'): 'ontology://concepts' and 'sdl_trace_concept'
- Strictly read-only: zero raw SQL tools, automatic Snapshot Pinning, RLS & PII masking.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
from typing import Any, TextIO

import jsonschema

from poc.archify_adapter import assert_zero_pii_or_row_leaks
from poc.sdl_engine import (
    ExecutionContext,
    ForbiddenAccessError,
    ObjectQuery,
    OntologyValidationError,
    PruningGateError,
    QuotaExceededError,
    SDLEngine,
    SnapshotNotFoundError,
    UnauthorizedAccessError,
    active_concept_graph,
    governed_format_checker,
    redact_emails,
)

ROOT = Path(__file__).resolve().parent.parent


def _redact_tree(node: Any) -> Any:
    """Deep copy where every string drops e-mail domains (owners of objectTypes/semanticViews, CWE-200)."""
    if isinstance(node, dict):
        return {key: _redact_tree(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_redact_tree(value) for value in node]
    if isinstance(node, str):
        return redact_emails(node)
    return node


class SDLMCPServer:
    """JSON-RPC 2.0 MCP dispatcher backed by SDLEngine and schemas/mcp-tools.json."""

    PROTOCOL_VERSION = "2025-03-26"

    # Standard JSON-RPC 2.0 & SDL-specific MCP error codes (schemas/mcp-tools.json)
    ERR_PARSE_ERROR = -32700
    ERR_INVALID_REQUEST = -32600
    ERR_METHOD_NOT_FOUND = -32601
    ERR_INVALID_PARAMS = -32602
    ERR_INTERNAL_ERROR = -32603

    ERR_UNAUTHORIZED = -32001
    ERR_FORBIDDEN = -32002
    ERR_QUOTA_EXCEEDED = -32003
    ERR_SNAPSHOT_NOT_FOUND = -32004
    ERR_PRUNING_GATE_REJECTED = -32005

    def __init__(
        self,
        engine: SDLEngine,
        mcp_spec_path: Path | None = None,
        default_context: ExecutionContext | None = None,
        max_calls_per_actor: int = 1_000,
        reference_time_utc: datetime | None = None,
    ) -> None:
        self.engine = engine
        spec_file = mcp_spec_path or (ROOT / "schemas" / "mcp-tools.json")
        self.mcp_spec: dict[str, Any] = json.loads(spec_file.read_text(encoding="utf-8"))
        self.default_context = default_context or ExecutionContext(
            actor_type="agent",
            actor_id="mcp-stdio-agent",
            tenant_id="tenant-a",
        )
        self.max_calls_per_actor = max_calls_per_actor
        self.reference_time_utc = reference_time_utc
        self._actor_call_counts: dict[str, int] = {}

        pagination: dict[str, Any] = self.mcp_spec.get("listPagination", {})
        self._list_cursor: str = pagination.get("cursor", "")
        first_size = pagination.get("firstPageSize")
        if not isinstance(first_size, int) or isinstance(first_size, bool) or first_size < 0:
            first_size = len(self.mcp_spec["tools"]) + len(self.mcp_spec["resources"])
        self._first_page_size: int = first_size
        self._tools_by_name: dict[str, dict[str, Any]] = {tool["name"]: tool for tool in self.mcp_spec["tools"]}
        self._input_validators: dict[str, jsonschema.Draft202012Validator] = {
            name: jsonschema.Draft202012Validator(tool["inputSchema"], format_checker=governed_format_checker())
            for name, tool in self._tools_by_name.items()
        }

    @staticmethod
    def _error_response(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {
                "code": code,
                "message": message,
            },
        }

    @staticmethod
    def _ok_response(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": result,
        }

    def _check_rate_limit(self, ctx: ExecutionContext) -> None:
        if ctx is None or not str(ctx.actor_id).strip():
            raise UnauthorizedAccessError("Authenticated actor_id is required")
        used = self._actor_call_counts.get(ctx.actor_id, 0)
        if used >= self.max_calls_per_actor:
            raise QuotaExceededError("Actor query rate-limit or FinOps quota exceeded")
        self._actor_call_counts[ctx.actor_id] = used + 1

    def _build_neutral_catalog(self) -> dict[str, Any]:
        """Returns neutral ontology metadata without exposing physical storage bindings."""
        return {
            "version": self.engine.ontology["version"],
            "objectTypes": _redact_tree(self.engine.ontology["objectTypes"]),
            "links": _redact_tree(self.engine.ontology.get("links", {})),
            "semanticViews": _redact_tree(self.engine.ontology.get("semanticViews", {})),
            "businessConceptsSummary": self._build_concepts_summary(),
        }

    def _build_concepts_summary(self) -> dict[str, Any]:
        graph = active_concept_graph(self.engine.ontology)
        by_kind: dict[str, int] = {}
        for concept in graph["concepts"]:
            by_kind[concept["kind"]] = by_kind.get(concept["kind"], 0) + 1
        return {
            "activeConcepts": len(graph["concepts"]),
            "activeRelationships": len(graph["relationships"]),
            "byKind": dict(sorted(by_kind.items())),
        }

    def _paged_list(self, params: dict[str, Any], items: list[Any], key: str) -> dict[str, Any]:
        """MCP cursor pagination over the declared list: page 1 = v2.7.0 items (unchanged), page 2 = v2.8.0 items."""
        first_page, second_page = items[: self._first_page_size], items[self._first_page_size :]
        cursor = params.get("cursor")
        if cursor is None:
            result: dict[str, Any] = {key: first_page}
            if second_page:
                result["nextCursor"] = self._list_cursor
            return result
        if isinstance(cursor, str) and cursor and cursor == self._list_cursor:
            return {key: second_page}
        raise OntologyValidationError("Invalid pagination cursor")

    def _build_standards_mapping(self) -> dict[str, Any]:
        mappings: list[dict[str, Any]] = []
        for obj_name, obj_def in self.engine.ontology["objectTypes"].items():
            for prop_name, prop_def in obj_def.get("properties", {}).items():
                std = prop_def.get("standard")
                if std:
                    mappings.append(
                        {
                            "objectType": obj_name,
                            "property": prop_name,
                            "system": std["system"],
                            "term": std["term"],
                            "match": std["match"],
                        }
                    )
        return {
            "version": self.engine.ontology["version"],
            "standards": mappings,
        }

    def _handle_resources_read(self, params: dict[str, Any]) -> dict[str, Any]:
        uri = params.get("uri")
        if not isinstance(uri, str) or not uri:
            raise OntologyValidationError("Missing or invalid resource 'uri'")

        if uri == "ontology://catalog":
            payload = self._build_neutral_catalog()
        elif uri == "ontology://standards":
            payload = self._build_standards_mapping()
        elif uri == "ontology://concepts":
            payload = {"version": self.engine.ontology["version"], **active_concept_graph(self.engine.ontology)}
            # Fail-closed (same guard as Explorer/Archify): no '@', no row URIs, no physical binding tokens.
            assert_zero_pii_or_row_leaks(payload, ontology=self.engine.ontology, redact_physical_bindings=True)
        else:
            raise OntologyValidationError(f"Unknown MCP resource URI: {uri}")

        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(payload, ensure_ascii=False, allow_nan=False),
                }
            ]
        }

    def _handle_tools_call(self, params: dict[str, Any], ctx: ExecutionContext) -> dict[str, Any]:
        self._check_rate_limit(ctx)

        tool_name = params.get("name")
        arguments = params.get("arguments", {})
        if not isinstance(tool_name, str) or tool_name not in self._tools_by_name:
            raise OntologyValidationError(f"Unknown or forbidden MCP tool: {tool_name}")
        if not isinstance(arguments, dict):
            raise OntologyValidationError("Tool 'arguments' must be a JSON object")

        validator = self._input_validators[tool_name]
        errors = list(validator.iter_errors(arguments))
        if errors:
            raise OntologyValidationError(f"Invalid tool arguments: {errors[0].message}")

        if tool_name == "sdl_query_objects":
            query = ObjectQuery(
                object_type=arguments["objectType"],
                properties=arguments.get("properties"),
                filters=arguments.get("filters", []),
                window=arguments.get("window"),
                traverse=arguments.get("traverse"),
                limit=arguments["limit"],
                snapshot_id=arguments.get("snapshotId"),
                branch=arguments.get("branch", "main"),
            )
            structured = self.engine.fetch(query, ctx)
        elif tool_name == "sdl_check_freshness":
            structured = self.engine.check_freshness(
                object_type=arguments["objectType"],
                ctx=ctx,
                reference_time_utc=self.reference_time_utc,
            )
        elif tool_name == "sdl_trace_concept":
            structured = self._trace_concept(arguments, ctx)
        else:  # pragma: no cover - guarded by _tools_by_name check
            raise OntologyValidationError(f"Unsupported tool: {tool_name}")

        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(structured, ensure_ascii=False, allow_nan=False),
                }
            ],
            "structuredContent": structured,
            "isError": False,
        }

    def _trace_concept(self, arguments: dict[str, Any], ctx: ExecutionContext) -> dict[str, Any]:
        concept = self.engine.resolve_concept(arguments["concept"], ctx=ctx)
        direction = arguments["direction"]
        if direction == "definition":
            result = {"conceptId": concept["id"], "direction": direction, "concept": concept}
        else:
            result = self.engine.trace_concept_lineage(
                concept_id=concept["id"],
                direction=direction,
                max_hops=arguments.get("maxHops", 3),
                window=arguments.get("window"),
                snapshot_id=arguments.get("snapshotId"),
                branch=arguments.get("branch", "main"),
                ctx=ctx,
            )
        # Fail-closed (same guard as ontology://concepts): a physical token surfaces as sanitized -32603.
        assert_zero_pii_or_row_leaks(result, ontology=self.engine.ontology, redact_physical_bindings=True)
        return result

    def handle_request(
        self,
        request: dict[str, Any],
        ctx: ExecutionContext | None = None,
    ) -> dict[str, Any] | None:
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
            req_id = request.get("id") if isinstance(request, dict) else None
            return self._error_response(req_id, self.ERR_INVALID_REQUEST, "Invalid JSON-RPC 2.0 request")

        method = request.get("method")
        is_notification = "id" not in request
        req_id = request.get("id")

        if not isinstance(method, str) or not method:
            return self._error_response(req_id, self.ERR_INVALID_REQUEST, "Missing JSON-RPC method")

        if is_notification and method.startswith("notifications/"):
            return None

        params = request.get("params") or {}
        if not isinstance(params, dict):
            return self._error_response(req_id, self.ERR_INVALID_PARAMS, "JSON-RPC 'params' must be an object")

        active_ctx = ctx if ctx is not None else self.default_context

        try:
            if method == "initialize":
                result = {
                    "protocolVersion": self.PROTOCOL_VERSION,
                    "capabilities": {
                        "resources": {"listChanged": False},
                        "tools": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": "sdl-governed-mcp-server",
                        "version": self.engine.ontology["version"],
                    },
                }
            elif method == "ping":
                result = {}
            elif method == "resources/list":
                result = self._paged_list(params, self.mcp_spec["resources"], "resources")
            elif method == "resources/read":
                result = self._handle_resources_read(params)
            elif method == "tools/list":
                result = self._paged_list(params, self.mcp_spec["tools"], "tools")
            elif method == "tools/call":
                result = self._handle_tools_call(params, active_ctx)
            else:
                return self._error_response(
                    req_id,
                    self.ERR_METHOD_NOT_FOUND,
                    f"Method not found: {method}",
                )
        except UnauthorizedAccessError as exc:
            return self._error_response(req_id, self.ERR_UNAUTHORIZED, str(exc))
        except ForbiddenAccessError as exc:
            return self._error_response(req_id, self.ERR_FORBIDDEN, str(exc))
        except QuotaExceededError as exc:
            return self._error_response(req_id, self.ERR_QUOTA_EXCEEDED, str(exc))
        except SnapshotNotFoundError as exc:
            return self._error_response(req_id, self.ERR_SNAPSHOT_NOT_FOUND, str(exc))
        except PruningGateError as exc:
            return self._error_response(req_id, self.ERR_PRUNING_GATE_REJECTED, str(exc))
        except OntologyValidationError as exc:
            return self._error_response(req_id, self.ERR_INVALID_PARAMS, str(exc))
        except Exception:
            # Sanitized fallback: never leak internal paths, SQL, or credentials
            return self._error_response(req_id, self.ERR_INTERNAL_ERROR, "Internal governed server error")

        if is_notification:
            return None
        return self._ok_response(req_id, result)

    def handle_json_line(
        self,
        raw_line: str,
        ctx: ExecutionContext | None = None,
    ) -> str | None:
        line = raw_line.strip()
        if not line:
            return None
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            resp = self._error_response(None, self.ERR_PARSE_ERROR, "Parse error: malformed JSON")
            return json.dumps(resp, ensure_ascii=False)

        response = self.handle_request(parsed, ctx=ctx)
        if response is None:
            return None
        return json.dumps(response, ensure_ascii=False)

    def serve_stdio(
        self,
        stdin: TextIO = sys.stdin,
        stdout: TextIO = sys.stdout,
        ctx: ExecutionContext | None = None,
    ) -> None:
        for raw_line in stdin:
            out = self.handle_json_line(raw_line, ctx=ctx)
            if out is not None:
                stdout.write(out + "\n")
                stdout.flush()


def create_default_server(tenant_id: str = "tenant-a", actor_id: str = "cli-agent") -> SDLMCPServer:
    engine = SDLEngine(
        ontology_path=ROOT / "examples" / "ontology.example.json",
        schema_path=ROOT / "schemas" / "ontology.schema.json",
    )
    engine.seed_initial_snapshot(
        orders=[
            {
                "order_id": "ORD-100",
                "tenant_id": "tenant-a",
                "customer_id": "CUST-01",
                "cust_email": "alice@example.org",
                "gross_total": "150.00",
                "contract_doc_uri": "s3://sdl-docs/contracts/ord-100.pdf",
                "updated_at": "2026-12-05T10:00:00Z",
            },
            {
                "order_id": "ORD-200",
                "tenant_id": "tenant-b",
                "customer_id": "CUST-02",
                "cust_email": "bob@example.org",
                "gross_total": "220.00",
                "contract_doc_uri": "s3://sdl-docs/contracts/ord-200.pdf",
                "updated_at": "2026-12-05T10:05:00Z",
            },
        ],
        shipments=[
            {
                "shipment_id": "SHP-900",
                "tenant_id": "tenant-a",
                "order_id": "ORD-100",
                "dispatched_at": "2026-12-05T10:12:00Z",
            }
        ],
    )
    default_ctx = ExecutionContext(actor_type="agent", actor_id=actor_id, tenant_id=tenant_id)
    return SDLMCPServer(engine=engine, default_context=default_ctx)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SDL Governed MCP JSON-RPC 2.0 Server (stdio)")
    parser.add_argument("--tenant-id", default="tenant-a", help="Authenticated tenant context")
    parser.add_argument("--actor-id", default="cli-agent", help="Authenticated actor identifier")
    args = parser.parse_args(argv)

    server = create_default_server(tenant_id=args.tenant_id, actor_id=args.actor_id)
    try:
        server.serve_stdio()
    finally:
        server.engine.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
