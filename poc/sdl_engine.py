"""
Single Data Layer (SDL) — Local Executable Reference Engine (PoC)
Author: David Sanz

Demonstrates:
1. Ontology-as-Code validation against schemas/ontology.schema.json
2. Governed Query Path (whitelist-only, deterministic RLS, PII masking)
3. Snapshot Pinning (deterministic SHA-256 reproducibility)
4. Write-Audit-Publish (WAP) isolated branches + Audit Gate
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jsonschema


@dataclass
class ExecutionContext:
    actor_type: str  # 'human' | 'agent'
    actor_id: str
    tenant_id: str
    user_permissions: set[str] = field(default_factory=set)


@dataclass
class ObjectQuery:
    object_type: str
    properties: list[str]
    filters: list[dict[str, Any]] = field(default_factory=list)
    limit: int = 100
    snapshot_id: str | None = None
    branch: str = "main"


class SDLEngine:
    MAX_POLICY_LIMIT = 10_000

    def __init__(self, ontology_path: Path, schema_path: Path) -> None:
        self.ontology = json.loads(ontology_path.read_text(encoding="utf-8"))
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        jsonschema.validate(self.ontology, schema)

        self._compile_mappings()
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        # Branch -> ordered list of snapshot_ids; snapshot_id -> physical table suffix
        self.branches: dict[str, list[str]] = {"main": ["snap_001"]}
        self.snapshots: dict[str, dict[str, list[dict[str, Any]]]] = {"snap_001": {}}

    def _compile_mappings(self) -> None:
        self.object_types = self.ontology["objectTypes"]
        self.bindings = self.ontology["bindings"]["iceberg-prod"]
        for obj_name, binding in self.bindings.items():
            if obj_name not in self.object_types:
                raise ValueError(f"Binding references unknown objectType: {obj_name}")
            declared_props = set(self.object_types[obj_name]["properties"].keys())
            for logical_prop in binding["columns"]:
                if logical_prop not in declared_props:
                    raise ValueError(f"Binding column '{logical_prop}' not declared in {obj_name}")

    def seed_initial_snapshot(self, orders: list[dict[str, Any]], shipments: list[dict[str, Any]]) -> None:
        self.snapshots["snap_001"]["Order"] = [dict(r) for r in orders]
        self.snapshots["snap_001"]["Shipment"] = [dict(r) for r in shipments]

    def create_wap_branch(self, branch_name: str, from_branch: str = "main") -> str:
        if branch_name in self.branches:
            raise ValueError(f"Branch '{branch_name}' already exists")
        head_snap = self.branches[from_branch][-1]
        self.branches[branch_name] = [head_snap]
        return head_snap

    def write_to_branch(self, branch_name: str, object_type: str, new_rows: list[dict[str, Any]]) -> str:
        if branch_name == "main":
            raise PermissionError("Direct writes to 'main' are forbidden; use a WAP branch.")
        if branch_name not in self.branches:
            raise ValueError(f"Unknown branch: {branch_name}")
        prev_snap = self.branches[branch_name][-1]
        new_snap = f"snap_{len(self.snapshots) + 1:03d}"
        copied_state = {k: [dict(r) for r in v] for k, v in self.snapshots[prev_snap].items()}
        copied_state.setdefault(object_type, []).extend([dict(r) for r in new_rows])
        self.snapshots[new_snap] = copied_state
        self.branches[branch_name].append(new_snap)
        return new_snap

    def audit_and_fast_forward(self, branch_name: str, object_type: str) -> tuple[bool, str]:
        """Audit Gate: enforces primaryKey uniqueness and non-null PK before fast-forward."""
        head_snap = self.branches[branch_name][-1]
        rows = self.snapshots[head_snap].get(object_type, [])
        pk_logical = self.object_types[object_type]["primaryKey"]
        pk_col = self.bindings[object_type]["columns"][pk_logical]

        seen: set[Any] = set()
        for row in rows:
            pk_val = row.get(pk_col)
            if pk_val is None or pk_val == "":
                return False, "AUDIT_FAILED: NULL_PRIMARY_KEY"
            if pk_val in seen:
                return False, f"AUDIT_FAILED: DUPLICATE_PRIMARY_KEY ({pk_val})"
            seen.add(pk_val)

        # Atomic fast-forward (metadata-only pointer advance)
        self.branches["main"].append(head_snap)
        return True, head_snap

    def fetch(self, query: ObjectQuery, ctx: ExecutionContext) -> dict[str, Any]:
        if query.object_type not in self.object_types:
            raise ValueError(f"Unknown objectType: {query.object_type}")
        if query.branch not in self.branches:
            raise ValueError(f"Unknown branch: {query.branch}")

        obj_def = self.object_types[query.object_type]
        binding = self.bindings[query.object_type]
        col_map = binding["columns"]

        # 1. Strict whitelist validation (prevents SQL injection / unknown fields)
        for prop in query.properties:
            if prop not in col_map:
                raise ValueError(f"Property '{prop}' is not in ontology whitelist for {query.object_type}")

        # 2. Resolve snapshotId (Snapshot Pinning)
        snap_id = query.snapshot_id or self.branches[query.branch][-1]
        if snap_id not in self.snapshots:
            raise ValueError(f"Snapshot '{snap_id}' not found or expired")

        # 3. Load snapshot into transient table & execute parameterized query with deterministic RLS
        raw_rows = self.snapshots[snap_id].get(query.object_type, [])
        phys_cols = list(col_map.values())
        cur = self.conn.cursor()
        cur.execute("DROP TABLE IF EXISTS _sdl_tmp")
        col_defs = ", ".join(f'"{c}" TEXT' for c in phys_cols)
        cur.execute(f"CREATE TEMP TABLE _sdl_tmp ({col_defs})")
        if raw_rows:
            placeholders = ", ".join("?" for _ in phys_cols)
            cur.executemany(
                f"INSERT INTO _sdl_tmp VALUES ({placeholders})",
                [[str(r.get(c)) if r.get(c) is not None else None for c in phys_cols] for r in raw_rows],
            )

        where_clauses: list[str] = []
        params: list[Any] = []

        # Deterministic RLS injection
        rls = obj_def.get("rlsPolicy", {})
        if rls.get("required"):
            tenant_phys = col_map[rls["tenantProperty"]]
            where_clauses.append(f'"{tenant_phys}" = ?')
            params.append(ctx.tenant_id)

        for flt in query.filters:
            prop = flt["property"]
            if prop not in col_map:
                raise ValueError(f"Filter property '{prop}' is not in ontology whitelist")
            phys = col_map[prop]
            op = flt["op"]
            if op == "eq":
                where_clauses.append(f'"{phys}" = ?')
                params.append(str(flt["value"]))
            else:
                raise ValueError(f"Unsupported filter op in PoC: {op}")

        select_sql = ", ".join(f'"{col_map[p]}" AS "{p}"' for p in query.properties)
        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        effective_limit = min(max(1, query.limit), self.MAX_POLICY_LIMIT)

        cur.execute(
            f"SELECT {select_sql} FROM _sdl_tmp {where_sql} LIMIT ?",
            [*params, effective_limit],
        )
        fetched = [dict(r) for r in cur.fetchall()]

        # 4. Server-side PII Masking
        pii_masked: list[str] = []
        can_read_pii = "pii:read" in ctx.user_permissions
        for prop in query.properties:
            prop_def = obj_def["properties"][prop]
            if prop_def["sensitivity"] == "pii" and not can_read_pii:
                pii_masked.append(prop)
                for row in fetched:
                    if row[prop] is not None:
                        row[prop] = "***REDACTED***"

        payload_hash = hashlib.sha256(
            json.dumps(fetched, sort_keys=True).encode("utf-8")
        ).hexdigest()

        return {
            "objectType": query.object_type,
            "snapshotId": snap_id,
            "branch": query.branch,
            "rows": fetched,
            "rowCount": len(fetched),
            "piiColumnsMasked": pii_masked,
            "sha256": payload_hash,
        }
