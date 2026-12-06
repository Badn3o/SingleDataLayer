"""
Single Data Layer (SDL) — Local Executable Reference Engine (PoC)
Author: David Sanz

Demonstrates:
1. Ontology-as-Code validation against schemas/ontology.schema.json (Draft 2020-12)
2. Governed Query Path (whitelist-only, deterministic RLS, PII masking, Pruning Gate)
3. Snapshot Pinning (deterministic SHA-256 reproducibility) & Freshness SLA checks
4. Write-Audit-Publish (WAP) isolated branches + Audit Gate
5. Governed ML / Data Science Batch Export without the 10,000-row interactive cap
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import jsonschema


class OntologyValidationError(ValueError):
    """Raised when an objectType, property, link, or filter violates the ontology whitelist."""


class SnapshotNotFoundError(ValueError):
    """Raised when a requested snapshotId or branch does not exist or has expired."""


class PruningGateError(ValueError):
    """Raised when querying a largeTable without a partition or temporal window filter."""


class UnauthorizedAccessError(PermissionError):
    """Raised when ExecutionContext lacks a valid authenticated actor identity."""


class ForbiddenAccessError(PermissionError):
    """Raised when RLS or PII governance policy denies the operation."""


class QuotaExceededError(RuntimeError):
    """Raised when FinOps byte budget or actor rate-limit is exceeded."""


@dataclass
class ExecutionContext:
    actor_type: str  # 'human' | 'agent'
    actor_id: str
    tenant_id: str
    user_permissions: set[str] = field(default_factory=set)


@dataclass
class ObjectQuery:
    object_type: str
    properties: list[str] | None = None
    filters: list[dict[str, Any]] = field(default_factory=list)
    window: dict[str, str] | None = None
    traverse: dict[str, Any] | None = None
    limit: int = 100
    snapshot_id: str | None = None
    branch: str = "main"


@dataclass
class BatchExportQuery:
    object_type: str
    properties: list[str]
    snapshot_id: str
    filters: list[dict[str, Any]] = field(default_factory=list)
    window: dict[str, str] | None = None
    branch: str = "main"
    format: str = "arrow-ipc-stream"
    batch_size_rows: int = 1024
    max_bytes_scanned: int = 104_857_600
    pii_masking_mode: str = "enforce-ontology"  # 'enforce-ontology' | 'deterministic-hash'


class SDLEngine:
    MAX_POLICY_LIMIT = 10_000
    _HMAC_PII_SALT = b"sdl-governed-pseudonymization-v1"

    def __init__(self, ontology_path: Path, schema_path: Path) -> None:
        self.ontology = json.loads(ontology_path.read_text(encoding="utf-8"))
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator(schema).validate(self.ontology)

        self._compile_mappings()
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        # Branch -> ordered list of snapshot_ids; snapshot_id -> entity rows
        self.branches: dict[str, list[str]] = {"main": ["snap_001"]}
        self.snapshots: dict[str, dict[str, list[dict[str, Any]]]] = {"snap_001": {}}

    def _compile_mappings(self) -> None:
        self.object_types = self.ontology["objectTypes"]
        self.links = self.ontology.get("links", {})
        self.bindings = self.ontology["bindings"]["iceberg-prod"]
        for obj_name, binding in self.bindings.items():
            if obj_name not in self.object_types:
                raise OntologyValidationError(f"Binding references unknown objectType: {obj_name}")
            declared_props = set(self.object_types[obj_name]["properties"].keys())
            for logical_prop in binding["columns"]:
                if logical_prop not in declared_props:
                    raise OntologyValidationError(
                        f"Binding column '{logical_prop}' not declared in {obj_name}"
                    )

    def seed_initial_snapshot(
        self,
        orders: list[dict[str, Any]],
        shipments: list[dict[str, Any]],
        customers: list[dict[str, Any]] | None = None,
    ) -> None:
        self.snapshots["snap_001"]["Order"] = [dict(r) for r in orders]
        self.snapshots["snap_001"]["Shipment"] = [dict(r) for r in shipments]
        if customers is not None:
            self.snapshots["snap_001"]["Customer"] = [dict(r) for r in customers]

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

    def _validate_actor_and_rls(self, obj_def: dict[str, Any], ctx: ExecutionContext) -> None:
        if ctx is None or not str(ctx.actor_id).strip():
            raise UnauthorizedAccessError("Authenticated actor_id is required")
        if "deny:all" in ctx.user_permissions:
            raise UnauthorizedAccessError("Actor lacks nominal query permission")
        rls = obj_def.get("rlsPolicy", {})
        if rls.get("required") and not str(ctx.tenant_id).strip():
            raise ForbiddenAccessError("RLS policy requires a valid tenant_id")

    @classmethod
    def _mask_value(cls, val: Any, policy: str) -> str:
        text = str(val)
        if policy == "hash":
            digest = hmac.new(cls._HMAC_PII_SALT, text.encode("utf-8"), hashlib.sha256).hexdigest()
            return f"hmac:{digest[:16]}"
        if policy == "partial":
            if "@" in text:
                local, _, domain = text.partition("@")
                prefix = local[0] if local else "*"
                return f"{prefix}***@{domain}"
            return f"{text[:2]}***" if len(text) > 2 else "***"
        return "***REDACTED***"

    def _build_query_plan(
        self,
        object_type: str,
        requested_props: list[str] | None,
        filters: list[dict[str, Any]],
        window: dict[str, str] | None,
        snapshot_id: str | None,
        branch: str,
        ctx: ExecutionContext,
    ) -> tuple[dict[str, Any], dict[str, Any], list[str], str, str, list[Any]]:
        if object_type not in self.object_types or object_type not in self.bindings:
            raise OntologyValidationError(f"Unknown objectType: {object_type}")
        if branch not in self.branches:
            raise OntologyValidationError(f"Unknown branch: {branch}")

        obj_def = self.object_types[object_type]
        self._validate_actor_and_rls(obj_def, ctx)

        binding = self.bindings[object_type]
        col_map: dict[str, str] = binding["columns"]
        props = list(requested_props) if requested_props else list(col_map.keys())
        if not props:
            raise OntologyValidationError("At least one property must be selected")

        for prop in props:
            if prop not in col_map:
                raise OntologyValidationError(
                    f"Property '{prop}' is not in ontology whitelist for {object_type}"
                )

        snap_id = snapshot_id or self.branches[branch][-1]
        if snap_id not in self.snapshots:
            raise SnapshotNotFoundError(f"Snapshot '{snap_id}' not found or expired")

        # Pruning Gate for largeTable entities (> 10 GB)
        if obj_def.get("largeTable", False):
            partition_phys = set(binding.get("partitionColumns", []))
            partition_phys.add(binding["freshnessColumn"])
            has_pruning_filter = window is not None or any(
                flt.get("property") in col_map and col_map[flt["property"]] in partition_phys
                for flt in filters
            )
            if not has_pruning_filter:
                raise PruningGateError(
                    f"Pruning gate rejected unpartitioned scan on largeTable '{object_type}'"
                )

        raw_rows = self.snapshots[snap_id].get(object_type, [])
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

        rls = obj_def.get("rlsPolicy", {})
        if rls.get("required"):
            tenant_phys = col_map[rls["tenantProperty"]]
            where_clauses.append(f'"{tenant_phys}" = ?')
            params.append(ctx.tenant_id)

        if window is not None:
            w_prop = window.get("property", "")
            if w_prop not in col_map:
                raise OntologyValidationError(
                    f"Window property '{w_prop}' is not in ontology whitelist"
                )
            w_phys = col_map[w_prop]
            where_clauses.append(f'"{w_phys}" >= ? AND "{w_phys}" <= ?')
            params.extend([str(window["from"]), str(window["to"])])

        for flt in filters:
            prop = flt.get("property", "")
            if prop not in col_map:
                raise OntologyValidationError(
                    f"Filter property '{prop}' is not in ontology whitelist"
                )
            phys = col_map[prop]
            prop_type = obj_def["properties"][prop]["type"]
            is_numeric = prop_type in ("number", "integer")
            col_expr = f'CAST("{phys}" AS REAL)' if is_numeric else f'"{phys}"'
            op = flt.get("op")
            val = flt.get("value")

            if op == "eq":
                where_clauses.append(f'"{phys}" = ?')
                params.append(str(val))
            elif op == "neq":
                where_clauses.append(f'"{phys}" != ?')
                params.append(str(val))
            elif op == "gte":
                where_clauses.append(f"{col_expr} >= ?")
                params.append(float(val) if is_numeric else str(val))
            elif op == "lte":
                where_clauses.append(f"{col_expr} <= ?")
                params.append(float(val) if is_numeric else str(val))
            elif op == "in":
                if not isinstance(val, list) or not val:
                    raise OntologyValidationError("Filter op 'in' requires a non-empty list")
                ph = ", ".join("?" for _ in val)
                where_clauses.append(f'"{phys}" IN ({ph})')
                params.extend(str(item) for item in val)
            elif op == "between":
                if not isinstance(val, (list, tuple)) or len(val) != 2:
                    raise OntologyValidationError("Filter op 'between' requires a 2-element range")
                where_clauses.append(f"{col_expr} BETWEEN ? AND ?")
                if is_numeric:
                    params.extend([float(val[0]), float(val[1])])
                else:
                    params.extend([str(val[0]), str(val[1])])
            elif op == "is_null":
                where_clauses.append(f'"{phys}" IS NULL')
            elif op == "is_not_null":
                where_clauses.append(f'"{phys}" IS NOT NULL')
            else:
                raise OntologyValidationError(f"Unsupported filter op: {op}")

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        return obj_def, binding, props, snap_id, where_sql, params

    def fetch(self, query: ObjectQuery, ctx: ExecutionContext) -> dict[str, Any]:
        if query.limit < 1:
            raise OntologyValidationError("Query limit must be >= 1")

        obj_def, binding, props, snap_id, where_sql, params = self._build_query_plan(
            object_type=query.object_type,
            requested_props=query.properties,
            filters=query.filters,
            window=query.window,
            snapshot_id=query.snapshot_id,
            branch=query.branch,
            ctx=ctx,
        )
        col_map = binding["columns"]
        effective_limit = min(query.limit, self.MAX_POLICY_LIMIT)

        # Include join source key internally if 1-hop traversal is requested
        traverse_cfg = query.traverse
        extra_source_key: str | None = None
        if traverse_cfg is not None:
            link_name = traverse_cfg.get("link", "")
            if link_name not in self.links:
                raise OntologyValidationError(f"Unknown ontology link: {link_name}")
            if traverse_cfg.get("maxDepth") != 1:
                raise OntologyValidationError("Only bounded 1-hop traversal (maxDepth=1) is allowed")
            link_def = self.links[link_name]
            if link_def["source"] != query.object_type:
                raise OntologyValidationError(
                    f"Link '{link_name}' starts at '{link_def['source']}', not '{query.object_type}'"
                )
            src_key = link_def["joinKeys"]["source"]
            if src_key not in props:
                extra_source_key = src_key

        select_props = [*props, extra_source_key] if extra_source_key else list(props)
        select_sql = ", ".join(f'"{col_map[p]}" AS "{p}"' for p in select_props)

        cur = self.conn.cursor()
        cur.execute(
            f"SELECT {select_sql} FROM _sdl_tmp {where_sql} LIMIT ?",
            [*params, effective_limit + 1],
        )
        raw_fetched = [dict(r) for r in cur.fetchall()]
        truncated = len(raw_fetched) > effective_limit
        fetched = raw_fetched[:effective_limit]

        # Server-side PII Masking
        pii_masked: list[str] = []
        can_read_pii = "pii:read" in ctx.user_permissions
        for prop in props:
            prop_def = obj_def["properties"][prop]
            if prop_def["sensitivity"] == "pii" and not can_read_pii:
                pii_masked.append(prop)
                policy = prop_def.get("maskingPolicy", "redact")
                if policy == "none":
                    policy = "redact"
                for row in fetched:
                    if row[prop] is not None:
                        row[prop] = self._mask_value(row[prop], policy)

        # Optional 1-hop governed traversal
        if traverse_cfg is not None:
            link_name = traverse_cfg["link"]
            link_def = self.links[link_name]
            target_type = link_def["target"]
            target_props = traverse_cfg.get("targetProperties", [])
            src_key = link_def["joinKeys"]["source"]
            tgt_key = link_def["joinKeys"]["target"]
            target_select = list(dict.fromkeys([*target_props, tgt_key]))

            target_res = self.fetch(
                ObjectQuery(
                    object_type=target_type,
                    properties=target_select,
                    limit=self.MAX_POLICY_LIMIT,
                    snapshot_id=snap_id,
                    branch=query.branch,
                ),
                ctx,
            )
            for masked_tprop in target_res["piiColumnsMasked"]:
                if masked_tprop in target_props:
                    pii_masked.append(f"{link_name}.{masked_tprop}")

            target_index: dict[Any, list[dict[str, Any]]] = {}
            for trow in target_res["rows"]:
                k_val = trow.get(tgt_key)
                projected = {tp: trow.get(tp) for tp in target_props}
                target_index.setdefault(k_val, []).append(projected)

            is_to_one = link_def["cardinality"] in ("1:1", "N:1")
            for row in fetched:
                fk_val = row.get(src_key)
                matches = target_index.get(fk_val, [])
                row[link_name] = (matches[0] if matches else None) if is_to_one else matches
                if extra_source_key:
                    row.pop(extra_source_key, None)

        payload_hash = hashlib.sha256(
            json.dumps(fetched, sort_keys=True).encode("utf-8")
        ).hexdigest()

        return {
            "objectType": query.object_type,
            "snapshotId": snap_id,
            "branch": query.branch,
            "rows": fetched,
            "rowCount": len(fetched),
            "truncated": truncated,
            "piiColumnsMasked": pii_masked,
            "sha256": payload_hash,
        }

    def check_freshness(
        self,
        object_type: str,
        ctx: ExecutionContext,
        reference_time_utc: datetime | None = None,
    ) -> dict[str, Any]:
        if object_type not in self.object_types or object_type not in self.bindings:
            raise OntologyValidationError(f"Unknown objectType: {object_type}")

        obj_def = self.object_types[object_type]
        self._validate_actor_and_rls(obj_def, ctx)
        binding = self.bindings[object_type]
        freshness_col = binding["freshnessColumn"]
        col_map = binding["columns"]

        head_snap = self.branches["main"][-1]
        rows = self.snapshots[head_snap].get(object_type, [])

        rls = obj_def.get("rlsPolicy", {})
        if rls.get("required"):
            tenant_phys = col_map[rls["tenantProperty"]]
            rows = [r for r in rows if r.get(tenant_phys) == ctx.tenant_id]

        timestamps = [str(r[freshness_col]) for r in rows if r.get(freshness_col)]
        latest_ts: str | None = max(timestamps) if timestamps else None
        sla_minutes = int(obj_def["freshnessSlaMinutes"])

        now_dt = reference_time_utc or datetime.now(timezone.utc)
        within_sla = False
        if latest_ts is not None:
            parsed_dt = datetime.fromisoformat(latest_ts.replace("Z", "+00:00"))
            age_minutes = (now_dt - parsed_dt).total_seconds() / 60.0
            within_sla = age_minutes <= sla_minutes

        declared_status = obj_def.get("status", "healthy")
        if declared_status == "deprecated":
            effective_status = "deprecated"
        elif not within_sla:
            effective_status = "degraded"
        else:
            effective_status = declared_status

        return {
            "objectType": object_type,
            "status": effective_status,
            "latestTimestampUtc": latest_ts,
            "slaMinutes": sla_minutes,
            "withinSla": within_sla,
        }

    def export_batch(
        self,
        query: BatchExportQuery,
        ctx: ExecutionContext,
    ) -> dict[str, Any]:
        """
        Governed ML / Data Science columnar batch stream export.
        Bypasses the 10,000-row JSON cap while enforcing mandatory Snapshot Pinning,
        RLS, server-side PII masking/deterministic hashing, and maxBytesScanned FinOps budget.
        """
        if not query.snapshot_id or not str(query.snapshot_id).strip():
            raise OntologyValidationError(
                "BatchExportQuery requires an explicit snapshotId for ML reproducibility"
            )
        if query.batch_size_rows < 1:
            raise OntologyValidationError("batch_size_rows must be >= 1")
        if query.max_bytes_scanned < 1:
            raise OntologyValidationError("max_bytes_scanned must be >= 1")

        obj_def, binding, props, snap_id, where_sql, params = self._build_query_plan(
            object_type=query.object_type,
            requested_props=query.properties,
            filters=query.filters,
            window=query.window,
            snapshot_id=query.snapshot_id,
            branch=query.branch,
            ctx=ctx,
        )
        col_map = binding["columns"]
        select_sql = ", ".join(f'"{col_map[p]}" AS "{p}"' for p in props)

        cur = self.conn.cursor()
        cur.execute(f"SELECT {select_sql} FROM _sdl_tmp {where_sql}", params)

        can_read_pii = "pii:read" in ctx.user_permissions
        pii_props: dict[str, str] = {}
        for prop in props:
            prop_def = obj_def["properties"][prop]
            if prop_def["sensitivity"] == "pii" and not can_read_pii:
                if query.pii_masking_mode == "deterministic-hash":
                    pii_props[prop] = "hash"
                else:
                    policy = prop_def.get("maskingPolicy", "redact")
                    pii_props[prop] = "redact" if policy == "none" else policy

        def _chunk_iterator() -> Iterator[dict[str, Any]]:
            bytes_scanned = 0
            chunk_idx = 0
            while True:
                batch = cur.fetchmany(query.batch_size_rows)
                if not batch:
                    break
                rows_out = [dict(r) for r in batch]
                for prop, policy in pii_props.items():
                    for row in rows_out:
                        if row[prop] is not None:
                            row[prop] = self._mask_value(row[prop], policy)

                # Columnar batch representation (property -> column vector) encoded as UTF-8 bytes
                columnar_batch = {p: [r[p] for r in rows_out] for p in props}
                payload_bytes = json.dumps(columnar_batch, separators=(",", ":")).encode("utf-8")
                bytes_scanned += len(payload_bytes)
                if bytes_scanned > query.max_bytes_scanned:
                    raise QuotaExceededError(
                        f"Batch export exceeded maxBytesScanned budget ({query.max_bytes_scanned} bytes)"
                    )
                yield {
                    "chunkIndex": chunk_idx,
                    "rowCount": len(rows_out),
                    "byteLength": len(payload_bytes),
                    "columns": columnar_batch,
                    "payload": payload_bytes,
                }
                chunk_idx += 1

        return {
            "objectType": query.object_type,
            "snapshotId": snap_id,
            "branch": query.branch,
            "format": query.format,
            "rlsEnforced": bool(obj_def.get("rlsPolicy", {}).get("required", False)),
            "piiColumnsMasked": list(pii_props.keys()),
            "chunks": _chunk_iterator(),
        }
