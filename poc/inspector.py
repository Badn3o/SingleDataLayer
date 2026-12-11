"""
Single Data Layer (SDL) — In-Process Ontology Inspector & Governance Simulator CLI
Author: David Sanz

Executes 100% in-process over SDLEngine, SDLMCPServer, and the zero-server HTML Explorer
without opening any network sockets or HTTP listeners.

Subcommands:
  python -m poc.inspector validate [--ontology PATH]
  python -m poc.inspector simulate --entity Order [--actor-id ID] [--tenant-id ID] [--with-window]
  python -m poc.inspector export-html --output build/sdl-ontology-explorer.html [--ontology PATH]
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

import jsonschema

from poc.archify_adapter import DEFAULT_ONTOLOGY_PATH, DEFAULT_ONTOLOGY_SCHEMA_PATH
from poc.mcp_server import SDLMCPServer
from poc.ontology_explorer import generate_explorer_html
from poc.snowflake_ontology_bridge import BridgeError, compile_sdl_to_snowflake_sql
from poc.sdl_engine import (
    ExecutionContext,
    OntologyValidationError,
    SDLEngine,
    validate_gs1_identifier,
    validate_ontology_invariants,
)


def _build_synthetic_seed(ontology: dict[str, Any], binding_env: str) -> dict[str, list[dict[str, Any]]]:
    """Builds minimal synthetic in-memory rows strictly from schema types for dry-run simulation."""
    bindings = ontology["bindings"][binding_env]
    seeded: dict[str, list[dict[str, Any]]] = {}

    for obj_name, obj_def in ontology.get("objectTypes", {}).items():
        bind_def = bindings.get(obj_name)
        if not isinstance(bind_def, dict):
            continue
        col_map: dict[str, str] = bind_def.get("columns", {})
        row: dict[str, Any] = {}
        for prop_name, prop_def in obj_def.get("properties", {}).items():
            phys_col = col_map.get(prop_name)
            if not phys_col:
                continue
            ptype = prop_def.get("type", "string")
            rls_prop = obj_def.get("rlsPolicy", {}).get("tenantProperty")
            std = prop_def.get("standard") or {}

            if prop_name == rls_prop:
                row[phys_col] = "tenant-sim"
            elif prop_def.get("sensitivity") == "pii":
                row[phys_col] = "subject@example.org"
            elif std.get("system") == "GS1":
                row[phys_col] = "4006381333931"
            elif ptype in ("integer", "number"):
                row[phys_col] = "100"
            elif ptype == "boolean":
                row[phys_col] = "true"
            elif ptype == "date":
                row[phys_col] = "2026-12-05"
            elif ptype == "timestamp":
                row[phys_col] = "2026-12-05T10:00:00Z"
            else:
                row[phys_col] = f"{obj_name.upper()}-SIM-001"
        fresh_col = bind_def.get("freshnessColumn")
        if fresh_col is not None and fresh_col not in row:
            row[fresh_col] = "2026-12-05T10:00:00Z"
        seeded[obj_name] = [row]
    return seeded


def run_validate(ontology_path: Path, schema_path: Path) -> tuple[int, dict[str, Any]]:
    raw = json.loads(ontology_path.read_text(encoding="utf-8"))
    schema = json.loads(schema_path.read_text(encoding="utf-8"))

    schema_errors = [
        {"path": ".".join(str(p) for p in err.absolute_path) or "<root>", "message": err.message}
        for err in jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker()).iter_errors(raw)
    ]
    invariant_issues = [
        {"code": iss.code, "path": iss.path, "message": iss.message}
        for iss in validate_ontology_invariants(raw)
    ]

    valid = len(schema_errors) == 0 and len(invariant_issues) == 0
    concepts_summary = _summarize_concepts(raw)
    egress_dry_run: dict[str, Any] | None = None
    if valid and concepts_summary["conceptCount"] > 0:
        egress_dry_run = _egress_dry_run(raw)
        valid = egress_dry_run["ok"]
    report = {
        "valid": valid,
        "version": raw.get("version"),
        "entityCount": len(raw.get("objectTypes", {})),
        "linkCount": len(raw.get("links", {})),
        "semanticViewCount": len(raw.get("semanticViews", {})),
        "schemaErrors": schema_errors,
        "invariantIssues": invariant_issues,
        "gs1SelfTestOk": validate_gs1_identifier("4006381333931", "GTIN"),
        "businessConcepts": concepts_summary,
        "snowflakeEgressDryRun": egress_dry_run,
    }
    return (0 if valid else 1), report


def _summarize_concepts(raw: dict[str, Any]) -> dict[str, Any]:
    concepts = raw.get("businessConcepts") or {}
    relationships = raw.get("conceptRelationships") or {}
    by_kind: dict[str, int] = {}
    by_status: dict[str, int] = {}
    for cdef in concepts.values() if isinstance(concepts, dict) else []:
        by_kind[str(cdef.get("kind"))] = by_kind.get(str(cdef.get("kind")), 0) + 1
        by_status[str(cdef.get("lifecycleStatus"))] = by_status.get(str(cdef.get("lifecycleStatus")), 0) + 1
    return {
        "conceptCount": sum(by_kind.values()),
        "byKind": dict(sorted(by_kind.items())),
        "byLifecycleStatus": dict(sorted(by_status.items())),
        "relationshipCount": len(relationships) if isinstance(relationships, dict) else 0,
    }


def _egress_dry_run(raw: dict[str, Any]) -> dict[str, Any]:
    """Compiles the Snowflake egress plan in memory (never executed) for every bindings environment."""
    try:
        plans = {env: compile_sdl_to_snowflake_sql(raw, binding_env=env) for env in sorted(raw["bindings"])}
    except BridgeError as exc:
        return {"ok": False, "error": str(exc)}
    return {
        "ok": True,
        "statementCount": {env: plan["statementCount"] for env, plan in plans.items()},
        "sha256": {env: plan["sha256"] for env, plan in plans.items()},
    }


def run_simulate(
    ontology_path: Path,
    schema_path: Path,
    *,
    entity: str,
    actor_id: str,
    tenant_id: str,
    permissions: set[str],
    with_window: bool,
    binding_env: str | None = None,
) -> tuple[int, dict[str, Any]]:
    try:
        engine = SDLEngine(ontology_path=ontology_path, schema_path=schema_path, binding_env=binding_env)
    except OntologyValidationError as exc:
        return 1, {"error": str(exc)}
    try:
        return _simulate_with_engine(engine, entity=entity, actor_id=actor_id, tenant_id=tenant_id,
                                     permissions=permissions, with_window=with_window)
    finally:
        engine.close()


def _simulate_with_engine(
    engine: SDLEngine,
    *,
    entity: str,
    actor_id: str,
    tenant_id: str,
    permissions: set[str],
    with_window: bool,
) -> tuple[int, dict[str, Any]]:
    synthetic_rows = _build_synthetic_seed(engine.ontology, engine.binding_env)
    for obj_name, rows in synthetic_rows.items():
        engine.snapshots["snap_001"][obj_name] = rows

    ctx = ExecutionContext(
        actor_type="agent",
        actor_id=actor_id,
        tenant_id=tenant_id,
        user_permissions=permissions,
    )
    mcp = SDLMCPServer(
        engine=engine,
        default_context=ctx,
        reference_time_utc=datetime(2026, 12, 5, 10, 10, 0, tzinfo=timezone.utc),
    )

    obj_def = engine.object_types.get(entity)
    if obj_def is None:
        return 1, {"error": f"Unknown objectType '{entity}'"}

    bound_props = list(engine.bindings.get(entity, {}).get("columns", {}).keys())
    args_payload: dict[str, Any] = {
        "objectType": entity,
        "properties": bound_props,
        "limit": 5,
    }
    if with_window:
        ts_prop = next(
            (p for p, d in obj_def["properties"].items() if d.get("type") in ("timestamp", "date") and p in bound_props),
            bound_props[0],
        )
        args_payload["window"] = {
            "property": ts_prop,
            "from": "2026-12-01T00:00:00Z",
            "to": "2026-12-31T23:59:59Z",
        }

    query_resp = mcp.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 101,
            "method": "tools/call",
            "params": {"name": "sdl_query_objects", "arguments": args_payload},
        },
        ctx=ctx,
    )
    fresh_resp = mcp.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 102,
            "method": "tools/call",
            "params": {"name": "sdl_check_freshness", "arguments": {"objectType": entity}},
        },
        ctx=ctx,
    )
    output = {
        "mode": "in-process-simulation",
        "networkSocketsOpened": 0,
        "entity": entity,
        "executionContext": {
            "actorId": actor_id,
            "tenantId": tenant_id,
            "permissions": sorted(permissions),
        },
        "queryResponse": query_resp,
        "freshnessResponse": fresh_resp,
    }
    has_error = "error" in (query_resp or {})
    return (1 if has_error else 0), output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="SDL In-Process Ontology Inspector & Governance Simulator (Zero-Socket CLI)"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate JSON Schema and cross-reference ontology invariants")
    p_val.add_argument("--ontology", type=Path, default=DEFAULT_ONTOLOGY_PATH)
    p_val.add_argument("--schema", type=Path, default=DEFAULT_ONTOLOGY_SCHEMA_PATH)

    p_sim = sub.add_parser("simulate", help="Simulate governed MCP query & freshness checks in-process")
    p_sim.add_argument("--ontology", type=Path, default=DEFAULT_ONTOLOGY_PATH)
    p_sim.add_argument("--schema", type=Path, default=DEFAULT_ONTOLOGY_SCHEMA_PATH)
    p_sim.add_argument("--entity", required=True, help="Target logical objectType (e.g., Order)")
    p_sim.add_argument("--actor-id", default="agent-inspector")
    p_sim.add_argument("--tenant-id", default="tenant-sim")
    p_sim.add_argument("--permissions", default="", help="Comma-separated permissions (e.g., pii:read)")
    p_sim.add_argument("--with-window", action="store_true", help="Attach temporal pruning window")
    p_sim.add_argument("--binding-env", default=None, help="Binding environment (e.g., snowflake-main)")

    p_html = sub.add_parser("export-html", help="Compile standalone file:// HTML Ontology Explorer")
    p_html.add_argument("--ontology", type=Path, default=DEFAULT_ONTOLOGY_PATH)
    p_html.add_argument("--schema", type=Path, default=DEFAULT_ONTOLOGY_SCHEMA_PATH)
    p_html.add_argument("--output", type=Path, required=True, help="Output .html path")
    p_html.add_argument("--locale", choices=("es", "en"), default="es")

    args = parser.parse_args(argv)

    if args.command == "validate":
        code, report = run_validate(args.ontology, args.schema)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return code

    if args.command == "simulate":
        perms = {p.strip() for p in args.permissions.split(",") if p.strip()}
        code, report = run_simulate(
            args.ontology,
            args.schema,
            entity=args.entity,
            actor_id=args.actor_id,
            tenant_id=args.tenant_id,
            permissions=perms,
            with_window=args.with_window,
            binding_env=args.binding_env,
        )
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return code

    if args.command == "export-html":
        html_doc = generate_explorer_html(
            args.ontology,
            schema_path=args.schema,
            locale=args.locale,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(html_doc, encoding="utf-8")
        print(
            json.dumps(
                {
                    "exported": str(args.output),
                    "bytes": len(html_doc.encode("utf-8")),
                    "zeroRow": True,
                    "zeroPhysicalBinding": True,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
