"""
Single Data Layer (SDL) — Verification Test Suite (Engine, ML Batch, MCP & Archify IR)
Author: David Sanz
"""

import ast
import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

import jsonschema

from poc.archify_adapter import (
    ArchifyProjectionError,
    _validate_structural_fallback,
    assert_zero_pii_or_row_leaks,
    discover_archify_schemas_dir,
    extract_physical_binding_tokens,
    generate_architecture_ir,
    generate_erd_ir,
    generate_lifecycle_ir,
    load_validated_ontology,
    validate_archify_ir,
)
from poc.mcp_server import SDLMCPServer
from poc.ontology_explorer import generate_explorer_html
from poc.sdl_engine import (
    BatchExportQuery,
    ExecutionContext,
    ObjectQuery,
    OntologyValidationError,
    QuotaExceededError,
    SDLEngine,
    validate_gs1_identifier,
    validate_ontology_invariants,
)

ROOT = Path(__file__).resolve().parent.parent


class TestSingleDataLayerPoC(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = SDLEngine(
            ontology_path=ROOT / "examples" / "ontology.example.json",
            schema_path=ROOT / "schemas" / "ontology.schema.json",
        )
        self.engine.seed_initial_snapshot(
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
            customers=[
                {
                    "customer_version_id": "CV-001",
                    "customer_id": "CUST-01",
                    "tenant_id": "tenant-a",
                    "segment": "enterprise",
                    "email": "alice@example.org",
                    "valid_from": "2026-01-01T00:00:00Z",
                    "valid_to": "9999-12-31T23:59:59Z",
                    "is_current": "true",
                }
            ],
        )
        self.mcp_spec = json.loads((ROOT / "schemas" / "mcp-tools.json").read_text(encoding="utf-8"))
        self.mcp = SDLMCPServer(
            engine=self.engine,
            default_context=ExecutionContext(
                actor_type="agent",
                actor_id="agent-1",
                tenant_id="tenant-a",
            ),
            reference_time_utc=datetime(2026, 12, 5, 10, 10, 0, tzinfo=timezone.utc),
        )

    def tearDown(self) -> None:
        self.engine.conn.close()

    def test_1_governed_query_rls_and_pii_masking(self) -> None:
        ctx = ExecutionContext(actor_type="agent", actor_id="agent-1", tenant_id="tenant-a")
        res = self.engine.fetch(
            ObjectQuery(object_type="Order", properties=["orderId", "customerEmail", "totalAmount"]),
            ctx,
        )
        self.assertEqual(res["rowCount"], 1)
        self.assertFalse(res["truncated"])
        self.assertEqual(res["rows"][0]["orderId"], "ORD-100")
        self.assertEqual(res["rows"][0]["customerEmail"], "***REDACTED***")
        self.assertEqual(res["piiColumnsMasked"], ["customerEmail"])

    def test_2_whitelist_blocks_injection_and_unknown_columns(self) -> None:
        ctx = ExecutionContext(actor_type="agent", actor_id="agent-1", tenant_id="tenant-a")
        with self.assertRaises(ValueError):
            self.engine.fetch(
                ObjectQuery(object_type="Order", properties=["orderId; DROP TABLE orders--"]),
                ctx,
            )

    def test_3_wap_rejects_duplicate_pk_and_protects_main(self) -> None:
        ctx = ExecutionContext(actor_type="human", actor_id="analyst-1", tenant_id="tenant-a")
        self.engine.create_wap_branch("wap_bad_batch")
        self.engine.write_to_branch(
            "wap_bad_batch",
            "Order",
            [
                {
                    "order_id": "ORD-100",  # Duplicate PK
                    "tenant_id": "tenant-a",
                    "cust_email": "dup@example.org",
                    "gross_total": "99.00",
                    "updated_at": "2026-12-05T11:00:00Z",
                }
            ],
        )
        ok, reason = self.engine.audit_and_fast_forward("wap_bad_batch", "Order")
        self.assertFalse(ok)
        self.assertIn("DUPLICATE_PRIMARY_KEY", reason)
        # main must remain untouched
        res_main = self.engine.fetch(ObjectQuery(object_type="Order", properties=["orderId"]), ctx)
        self.assertEqual(res_main["rowCount"], 1)

    def test_4_snapshot_pinning_deterministic_after_new_commit(self) -> None:
        ctx = ExecutionContext(actor_type="agent", actor_id="agent-1", tenant_id="tenant-a")
        res_before = self.engine.fetch(
            ObjectQuery(object_type="Order", properties=["orderId", "totalAmount"]),
            ctx,
        )
        pinned_snap = res_before["snapshotId"]

        # Promote a valid WAP batch to main
        self.engine.create_wap_branch("wap_good_batch")
        self.engine.write_to_branch(
            "wap_good_batch",
            "Order",
            [
                {
                    "order_id": "ORD-101",
                    "tenant_id": "tenant-a",
                    "cust_email": "carol@example.org",
                    "gross_total": "300.00",
                    "updated_at": "2026-12-05T12:00:00Z",
                }
            ],
        )
        ok, _ = self.engine.audit_and_fast_forward("wap_good_batch", "Order")
        self.assertTrue(ok)

        # Latest main now has 2 rows for tenant-a
        res_latest = self.engine.fetch(
            ObjectQuery(object_type="Order", properties=["orderId", "totalAmount"]),
            ctx,
        )
        self.assertEqual(res_latest["rowCount"], 2)

        # Querying with pinned snapshotId must reproduce exact SHA-256
        res_pinned = self.engine.fetch(
            ObjectQuery(object_type="Order", properties=["orderId", "totalAmount"], snapshot_id=pinned_snap),
            ctx,
        )
        self.assertEqual(res_pinned["sha256"], res_before["sha256"])

    def test_5_mcp_resources_list_and_read_catalog_and_standards(self) -> None:
        res_list = self.mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "resources/list"})
        self.assertIsNotNone(res_list)
        uris = [r["uri"] for r in res_list["result"]["resources"]]
        self.assertEqual(uris, ["ontology://catalog", "ontology://standards"])

        res_cat = self.mcp.handle_request(
            {"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": "ontology://catalog"}}
        )
        catalog_data = json.loads(res_cat["result"]["contents"][0]["text"])
        self.assertIn("Order", catalog_data["objectTypes"])
        self.assertIn("Customer", catalog_data["objectTypes"])
        self.assertIn("semanticViews", catalog_data)
        # Neutral catalog must not leak physical storage bindings
        self.assertNotIn("bindings", catalog_data)

        res_std = self.mcp.handle_request(
            {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "ontology://standards"}}
        )
        standards_data = json.loads(res_std["result"]["contents"][0]["text"])
        terms = {entry["term"] for entry in standards_data["standards"]}
        self.assertTrue({"orderNumber", "email", "identifier"}.issubset(terms))

    def test_6_mcp_tools_list_and_sdl_query_objects_with_auto_snapshot_and_pii_masking(self) -> None:
        tools_res = self.mcp.handle_request({"jsonrpc": "2.0", "id": 10, "method": "tools/list"})
        tool_names = [t["name"] for t in tools_res["result"]["tools"]]
        self.assertEqual(tool_names, ["sdl_query_objects", "sdl_check_freshness"])

        call_res = self.mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "sdl_query_objects",
                    "arguments": {
                        "objectType": "Shipment",
                        "properties": ["shipmentId", "orderId"],
                        "traverse": {
                            "link": "shipmentOfOrder",
                            "targetProperties": ["orderId", "customerEmail", "totalAmount"],
                            "maxDepth": 1,
                        },
                        "limit": 10,
                    },
                },
            }
        )
        self.assertNotIn("error", call_res)
        structured = call_res["result"]["structuredContent"]

        # Validate output strictly against schemas/mcp-tools.json outputSchema
        query_out_schema = self.mcp_spec["tools"][0]["outputSchema"]
        jsonschema.Draft202012Validator(query_out_schema).validate(structured)

        self.assertEqual(structured["snapshotId"], "snap_001")
        self.assertEqual(structured["rowCount"], 1)
        self.assertEqual(structured["rows"][0]["shipmentId"], "SHP-900")
        # 1-hop traversed target entity must also have PII masked
        self.assertEqual(structured["rows"][0]["shipmentOfOrder"]["customerEmail"], "***REDACTED***")
        self.assertIn("shipmentOfOrder.customerEmail", structured["piiColumnsMasked"])

        # Partial masking verification on SCD2 Customer entity
        cust_res = self.mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": "sdl_query_objects",
                    "arguments": {
                        "objectType": "Customer",
                        "properties": ["customerId", "email", "segment"],
                        "limit": 5,
                    },
                },
            }
        )
        cust_row = cust_res["result"]["structuredContent"]["rows"][0]
        self.assertEqual(cust_row["email"], "a***@example.org")

    def test_7_mcp_sdl_check_freshness_healthy_and_scoped_degradation(self) -> None:
        fresh_ok = self.mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 20,
                "method": "tools/call",
                "params": {
                    "name": "sdl_check_freshness",
                    "arguments": {"objectType": "Order"},
                },
            }
        )
        structured_ok = fresh_ok["result"]["structuredContent"]
        fresh_out_schema = self.mcp_spec["tools"][1]["outputSchema"]
        jsonschema.Draft202012Validator(fresh_out_schema).validate(structured_ok)
        self.assertEqual(structured_ok["status"], "healthy")
        self.assertTrue(structured_ok["withinSla"])
        self.assertEqual(structured_ok["latestTimestampUtc"], "2026-12-05T10:00:00Z")

        # Advance clock past the 15-minute SLA -> Scoped Fail-Closed marks Order as 'degraded'
        stale_server = SDLMCPServer(
            engine=self.engine,
            reference_time_utc=datetime(2026, 12, 5, 11, 0, 0, tzinfo=timezone.utc),
        )
        fresh_stale = stale_server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 21,
                "method": "tools/call",
                "params": {
                    "name": "sdl_check_freshness",
                    "arguments": {"objectType": "Order"},
                },
            }
        )
        structured_stale = fresh_stale["result"]["structuredContent"]
        self.assertEqual(structured_stale["status"], "degraded")
        self.assertFalse(structured_stale["withinSla"])

    def test_8_mcp_error_codes_injection_snapshot_method_and_governance_gates(self) -> None:
        # (a) -32602 Invalid params on SQL injection / unlisted property
        err_inj = self.mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 30,
                "method": "tools/call",
                "params": {
                    "name": "sdl_query_objects",
                    "arguments": {
                        "objectType": "Order",
                        "properties": ["orderId; DROP TABLE orders--"],
                        "limit": 10,
                    },
                },
            }
        )
        self.assertEqual(err_inj["error"]["code"], -32602)

        # (b) -32004 Snapshot not found or expired
        err_snap = self.mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 31,
                "method": "tools/call",
                "params": {
                    "name": "sdl_query_objects",
                    "arguments": {
                        "objectType": "Order",
                        "properties": ["orderId"],
                        "limit": 10,
                        "snapshotId": "snap_expired_999",
                    },
                },
            }
        )
        self.assertEqual(err_snap["error"]["code"], -32004)

        # (c) -32601 Unknown JSON-RPC method
        err_method = self.mcp.handle_request(
            {"jsonrpc": "2.0", "id": 32, "method": "sql/executeRaw"}
        )
        self.assertEqual(err_method["error"]["code"], -32601)

        # -32700 Parse error on malformed JSON line
        raw_parse_err = self.mcp.handle_json_line("{malformed_json")
        self.assertEqual(json.loads(raw_parse_err)["error"]["code"], -32700)

        # -32001 Unauthorized when actor_id is empty
        err_unauth = self.mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 33,
                "method": "tools/call",
                "params": {
                    "name": "sdl_query_objects",
                    "arguments": {"objectType": "Order", "limit": 5},
                },
            },
            ctx=ExecutionContext(actor_type="agent", actor_id="", tenant_id="tenant-a"),
        )
        self.assertEqual(err_unauth["error"]["code"], -32001)

        # -32002 Forbidden when RLS tenant_id is missing
        err_forbid = self.mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 34,
                "method": "tools/call",
                "params": {
                    "name": "sdl_query_objects",
                    "arguments": {"objectType": "Order", "limit": 5},
                },
            },
            ctx=ExecutionContext(actor_type="agent", actor_id="agent-1", tenant_id=""),
        )
        self.assertEqual(err_forbid["error"]["code"], -32002)

        # -32003 Quota exceeded when actor exceeds rate limit
        throttled_mcp = SDLMCPServer(engine=self.engine, max_calls_per_actor=1)
        first_ok = throttled_mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 35,
                "method": "tools/call",
                "params": {"name": "sdl_check_freshness", "arguments": {"objectType": "Order"}},
            }
        )
        self.assertIn("result", first_ok)
        second_quota = throttled_mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 36,
                "method": "tools/call",
                "params": {"name": "sdl_check_freshness", "arguments": {"objectType": "Order"}},
            }
        )
        self.assertEqual(second_quota["error"]["code"], -32003)

        # -32005 Pruning gate rejected on largeTable without window or partition filter
        self.engine.object_types["Order"]["largeTable"] = True
        try:
            err_pruning = self.mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 37,
                    "method": "tools/call",
                    "params": {
                        "name": "sdl_query_objects",
                        "arguments": {
                            "objectType": "Order",
                            "properties": ["orderId"],
                            "limit": 5,
                        },
                    },
                }
            )
            self.assertEqual(err_pruning["error"]["code"], -32005)
        finally:
            self.engine.object_types["Order"]["largeTable"] = False

    def test_9_mcp_stdio_cli_executable_roundtrip(self) -> None:
        stdin_lines = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "sdl_query_objects",
                            "arguments": {
                                "objectType": "Order",
                                "properties": ["orderId", "customerEmail"],
                                "limit": 5,
                            },
                        },
                    }
                ),
            ]
        ) + "\n"

        proc = subprocess.run(
            [sys.executable, "-m", "poc.mcp_server", "--tenant-id", "tenant-a", "--actor-id", "cli-test"],
            input=stdin_lines,
            capture_output=True,
            text=True,
            cwd=str(ROOT),
            check=True,
        )
        out_lines = [json.loads(line) for line in proc.stdout.strip().splitlines()]
        # Notification produces no response; 2 responses expected for id=1 and id=2
        self.assertEqual(len(out_lines), 2)
        self.assertEqual(out_lines[0]["id"], 1)
        self.assertEqual(out_lines[0]["result"]["serverInfo"]["name"], "sdl-governed-mcp-server")
        self.assertEqual(out_lines[1]["id"], 2)
        rows = out_lines[1]["result"]["structuredContent"]["rows"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["customerEmail"], "***REDACTED***")

    def test_10_ml_batch_export_bypasses_10k_cap_with_snapshot_rls_and_pii_hash(self) -> None:
        ctx = ExecutionContext(actor_type="human", actor_id="ds-pipeline-1", tenant_id="tenant-a")
        self.engine.create_wap_branch("sandbox_ml_train")
        bulk_orders = [
            {
                "order_id": f"ORD-ML-{i:05d}",
                "tenant_id": "tenant-a" if i < 12_500 else "tenant-b",
                "customer_id": f"CUST-{i % 100:03d}",
                "cust_email": f"user{i % 100}@example.org",
                "gross_total": "42.50",
                "updated_at": "2026-12-05T12:00:00Z",
            }
            for i in range(13_000)
        ]
        ml_snap = self.engine.write_to_branch("sandbox_ml_train", "Order", bulk_orders)

        # Missing snapshot_id must be rejected
        with self.assertRaises(OntologyValidationError):
            self.engine.export_batch(
                BatchExportQuery(
                    object_type="Order",
                    properties=["orderId", "customerEmail"],
                    snapshot_id="",
                    branch="sandbox_ml_train",
                ),
                ctx,
            )

        # Valid export streams > 10,000 tenant-a rows (1 initial + 12,500 bulk = 12,501) without truncation
        stream = self.engine.export_batch(
            BatchExportQuery(
                object_type="Order",
                properties=["orderId", "customerEmail", "totalAmount"],
                snapshot_id=ml_snap,
                branch="sandbox_ml_train",
                batch_size_rows=4_000,
                max_bytes_scanned=50_000_000,
                pii_masking_mode="deterministic-hash",
            ),
            ctx,
        )
        self.assertEqual(stream["snapshotId"], ml_snap)
        self.assertTrue(stream["rlsEnforced"])
        self.assertEqual(stream["piiColumnsMasked"], ["customerEmail"])

        chunks = list(stream["chunks"])
        total_exported = sum(c["rowCount"] for c in chunks)
        self.assertEqual(total_exported, 12_501)
        # Verify deterministic HMAC pseudonymization (zero cleartext emails)
        sample_emails = chunks[0]["columns"]["customerEmail"]
        self.assertTrue(all(val.startswith("hmac:") and "@" not in val for val in sample_emails))

        # Tight max_bytes_scanned budget must abort with QuotaExceededError
        tight_stream = self.engine.export_batch(
            BatchExportQuery(
                object_type="Order",
                properties=["orderId", "customerEmail"],
                snapshot_id=ml_snap,
                branch="sandbox_ml_train",
                batch_size_rows=2_000,
                max_bytes_scanned=512,
            ),
            ctx,
        )
        with self.assertRaises(QuotaExceededError):
            list(tight_stream["chunks"])

    def test_11_archify_erd_ir_schema_validation_fk_refs_and_governance_metadata(self) -> None:
        erd_ir = generate_erd_ir(ROOT / "examples" / "ontology.example.json")
        erd_ir_repeat = generate_erd_ir()

        # Deterministic projection invariant (identical SHA-256 across invocations)
        hash_a = hashlib.sha256(json.dumps(erd_ir, sort_keys=True).encode("utf-8")).hexdigest()
        hash_b = hashlib.sha256(json.dumps(erd_ir_repeat, sort_keys=True).encode("utf-8")).hexdigest()
        self.assertEqual(hash_a, hash_b)

        self.assertEqual(erd_ir["schema_version"], 1)
        self.assertEqual(erd_ir["diagram_type"], "erd")

        entities_by_id = {ent["id"]: ent for ent in erd_ir["entities"]}
        self.assertEqual(set(entities_by_id.keys()), {"Order", "Shipment", "Customer"})

        # Verify FK attributes carry mandatory Entity.attr references (erd.schema.json conditional)
        fk_refs_found: dict[str, str] = {}
        attr_types_by_fqn: dict[str, str] = {}
        for ent_id, ent in entities_by_id.items():
            for attr in ent["attributes"]:
                fqn = f"{ent_id}.{attr['name']}"
                attr_types_by_fqn[fqn] = attr["type"]
                key = attr.get("key")
                is_fk = key == "fk" or (isinstance(key, list) and "fk" in key)
                if is_fk:
                    self.assertIn("references", attr)
                    self.assertRegex(attr["references"], r"^[^.]+\.[^.]+$")
                    fk_refs_found[fqn] = attr["references"]

        self.assertEqual(fk_refs_found["Order.customerId"], "Customer.customerId")
        self.assertEqual(fk_refs_found["Shipment.orderId"], "Order.orderId")

        # Verify governance annotations (PII masking, RAG preRetrievalRls, SCD2) in attribute metadata
        self.assertIn("PII:redact", attr_types_by_fqn["Order.customerEmail"])
        self.assertIn("PII:partial", attr_types_by_fqn["Customer.email"])
        self.assertIn("RAG:preRLS", attr_types_by_fqn["Order.contractDocRef"])
        self.assertIn("SCD2", attr_types_by_fqn["Customer.validFrom"])

        # Verify relationships preserve empirical coverage & non-identifying dashed invariant
        rels_by_id = {rel["id"]: rel for rel in erd_ir["relationships"]}
        self.assertIn("shipmentOfOrder", rels_by_id)
        self.assertIn("orderOfCustomer", rels_by_id)
        self.assertIn("99.4%", rels_by_id["shipmentOfOrder"]["label"])
        self.assertIn("98.7%", rels_by_id["orderOfCustomer"]["label"])
        for rel in erd_ir["relationships"]:
            if rel.get("identifying") is False:
                self.assertEqual(rel.get("variant"), "dashed")

        # Validate against real Archify schemas if scratch/archify is present, plus structural fallback
        schemas_dir = discover_archify_schemas_dir()
        validated_with_real_schemas = validate_archify_ir(erd_ir, schemas_dir=schemas_dir)
        if schemas_dir is not None:
            self.assertTrue(validated_with_real_schemas)
        _validate_structural_fallback(erd_ir)

    def test_12_archify_lifecycle_v3_and_architecture_ir_validation(self) -> None:
        lifecycle_ir = generate_lifecycle_ir(ROOT / "examples" / "ontology.example.json")
        self.assertEqual(lifecycle_ir["schema_version"], 3)
        self.assertEqual(lifecycle_ir["diagram_type"], "lifecycle")
        self.assertRegex(lifecycle_ir["meta"]["output"], r"^[^/\\]+\.html$")

        main_path = lifecycle_ir["mainPath"]
        self.assertGreaterEqual(len(main_path), 2)
        state_ids = {st["id"] for st in lifecycle_ir["states"]}
        self.assertTrue(
            {
                "ingest_staging",
                "schema_contract_gate",
                "fast_forward_main",
                "healthy",
                "degraded",
                "deprecated",
                "quarantine_branch",
                "dlq_rejected",
            }.issubset(state_ids)
        )

        # Every consecutive mainPath pair must have an explicit transition
        edge_pairs = {(tr["from"], tr["to"]) for tr in lifecycle_ir["transitions"]}
        for idx in range(len(main_path) - 1):
            self.assertIn((main_path[idx], main_path[idx + 1]), edge_pairs)

        arch_ir = generate_architecture_ir(ROOT / "examples" / "ontology.example.json")
        self.assertEqual(arch_ir["schema_version"], 1)
        self.assertEqual(arch_ir["diagram_type"], "architecture")
        self.assertEqual(arch_ir["layout"], {"mode": "auto"})

        schemas_dir = discover_archify_schemas_dir()
        lc_real = validate_archify_ir(lifecycle_ir, schemas_dir=schemas_dir)
        ar_real = validate_archify_ir(arch_ir, schemas_dir=schemas_dir)
        if schemas_dir is not None:
            self.assertTrue(lc_real)
            self.assertTrue(ar_real)
        _validate_structural_fallback(lifecycle_ir)
        _validate_structural_fallback(arch_ir)

    def test_13_archify_zero_pii_guardrail_and_cli_execution(self) -> None:
        seeded_business_and_pii_literals = [
            "alice@example.org",
            "bob@example.org",
            "ORD-100",
            "ORD-200",
            "SHP-900",
            "CUST-01",
            "CUST-02",
            "CV-001",
            "tenant-a",
            "tenant-b",
            "150.00",
            "220.00",
            "s3://sdl-docs/contracts/ord-100.pdf",
            "s3://sdl-docs/contracts/ord-200.pdf",
        ]

        for ir_doc in (generate_erd_ir(), generate_lifecycle_ir(), generate_architecture_ir()):
            assert_zero_pii_or_row_leaks(ir_doc, forbidden_literals=seeded_business_and_pii_literals)
            serialized = json.dumps(ir_doc, ensure_ascii=False)
            self.assertIsNone(re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", serialized))

        # Guardrail must reject PII email injection, storage row URIs, and raw row snapshots
        contaminated = copy.deepcopy(generate_erd_ir())
        contaminated["cards"][0]["items"].append("Sample row: alice@example.org")
        with self.assertRaises(ArchifyProjectionError):
            assert_zero_pii_or_row_leaks(contaminated)

        with self.assertRaises(ArchifyProjectionError):
            load_validated_ontology({"rows": [{"order_id": "ORD-100"}]})

        # Verify standalone CLI compiles valid ERD JSON to stdout
        proc = subprocess.run(
            [sys.executable, "-m", "poc.archify_adapter", "--diagram", "erd"],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
            check=True,
        )
        cli_ir = json.loads(proc.stdout)
        self.assertEqual(cli_ir["diagram_type"], "erd")
        self.assertEqual(cli_ir["schema_version"], 1)

    def test_14_imperative_ontology_invariants_catch_cross_reference_errors(self) -> None:
        base = json.loads((ROOT / "examples" / "ontology.example.json").read_text(encoding="utf-8"))
        self.assertEqual(validate_ontology_invariants(base), [])

        # 1. Link type mismatch
        bad_link = copy.deepcopy(base)
        bad_link["objectTypes"]["Shipment"]["properties"]["orderId"]["type"] = "integer"
        codes = {i.code for i in validate_ontology_invariants(bad_link)}
        self.assertIn("LINK_TYPE_MISMATCH", codes)

        # 2. Unbound property missing from both columns and unbound
        bad_unbound = copy.deepcopy(base)
        bad_unbound["bindings"]["iceberg-prod"]["Order"]["unbound"] = []
        codes = {i.code for i in validate_ontology_invariants(bad_unbound)}
        self.assertIn("UNBOUND_PROPERTY", codes)

        # 3. Conflict: property simultaneously in columns and unbound
        bad_conflict = copy.deepcopy(base)
        bad_conflict["bindings"]["iceberg-prod"]["Order"]["unbound"].append("orderId")
        codes = {i.code for i in validate_ontology_invariants(bad_conflict)}
        self.assertIn("UNBOUND_CONFLICT", codes)

        # 4. Unknown PK, invalid SCD2 type, and unknown group
        bad_meta = copy.deepcopy(base)
        bad_meta["objectTypes"]["Order"]["primaryKey"] = "ghostPk"
        bad_meta["objectTypes"]["Order"]["group"] = "nonexistent_group"
        bad_meta["objectTypes"]["Customer"]["properties"]["isCurrent"]["type"] = "string"
        codes = {i.code for i in validate_ontology_invariants(bad_meta)}
        self.assertTrue({"UNKNOWN_PRIMARY_KEY", "UNKNOWN_GROUP", "INVALID_SCD2_PROPERTY"}.issubset(codes))

    def test_15_gs1_modulo_10_validation_and_wap_audit_gate(self) -> None:
        # Valid GTIN-13, GTIN-8, GTIN-14, GLN-13, SSCC-18
        self.assertTrue(validate_gs1_identifier("4006381333931", "GTIN"))
        self.assertTrue(validate_gs1_identifier("96385074", "GTIN"))
        self.assertTrue(validate_gs1_identifier("14006381333938", "GTIN"))
        self.assertTrue(validate_gs1_identifier("8412345000010", "GLN"))
        self.assertTrue(validate_gs1_identifier("003456789012345670", "SSCC"))

        # Corrupted check digit or wrong length must fail
        self.assertFalse(validate_gs1_identifier("4006381333932", "GTIN"))
        self.assertFalse(validate_gs1_identifier("40063813339", "GTIN"))
        self.assertFalse(validate_gs1_identifier("ABC6381333931", "GTIN"))

        # WAP Audit Gate rejects Shipment with invalid GS1 GTIN check digit
        self.engine.create_wap_branch("wap_bad_gtin")
        self.engine.write_to_branch(
            "wap_bad_gtin",
            "Shipment",
            [
                {
                    "shipment_id": "SHP-901",
                    "tenant_id": "tenant-a",
                    "order_id": "ORD-100",
                    "package_gtin": "4006381333939",  # Invalid check digit (expected 1)
                    "dispatched_at": "2026-12-05T11:00:00Z",
                }
            ],
        )
        ok, reason = self.engine.audit_and_fast_forward("wap_bad_gtin", "Shipment")
        self.assertFalse(ok)
        self.assertIn("INVALID_GS1_GTIN", reason)

        # WAP Audit Gate promotes Shipment with valid GS1 GTIN
        self.engine.create_wap_branch("wap_good_gtin")
        self.engine.write_to_branch(
            "wap_good_gtin",
            "Shipment",
            [
                {
                    "shipment_id": "SHP-902",
                    "tenant_id": "tenant-a",
                    "order_id": "ORD-100",
                    "package_gtin": "4006381333931",
                    "dispatched_at": "2026-12-05T11:05:00Z",
                }
            ],
        )
        ok_good, _ = self.engine.audit_and_fast_forward("wap_good_gtin", "Shipment")
        self.assertTrue(ok_good)

    def test_16_archify_redacts_physical_bindings_by_default_and_blocks_leaks(self) -> None:
        ont = json.loads((ROOT / "examples" / "ontology.example.json").read_text(encoding="utf-8"))
        phys_tokens = extract_physical_binding_tokens(ont)
        self.assertIn("sdl.commerce.orders", phys_tokens)
        self.assertIn("customers_scd2", phys_tokens)
        self.assertIn("cust_email", phys_tokens)

        arch_ir = generate_architecture_ir(ont)
        serialized = json.dumps(arch_ir)
        self.assertNotIn("sdl.commerce.orders", serialized)
        self.assertNotIn("customers_scd2", serialized)

        # Injecting a physical table token into neutral IR must trigger ArchifyProjectionError
        leaked_ir = copy.deepcopy(arch_ir)
        leaked_ir["components"][0]["sublabel"] = "sdl.commerce.orders"
        with self.assertRaises(ArchifyProjectionError):
            assert_zero_pii_or_row_leaks(leaked_ir, ontology=ont, redact_physical_bindings=True)

    def test_17_standalone_html_explorer_csp_zero_leak_and_script_escape(self) -> None:
        ont = json.loads((ROOT / "examples" / "ontology.example.json").read_text(encoding="utf-8"))
        # Inject hostile closing tag in description to verify script-breakout neutralization
        ont["objectTypes"]["Order"]["description"] = "Orden </script><script>alert(1)</script> segura."
        html_doc = generate_explorer_html(ont)

        self.assertIn("Content-Security-Policy", html_doc)
        self.assertIn("default-src 'none'", html_doc)
        self.assertNotIn("</script><script>alert(1)", html_doc)
        self.assertIsNone(re.search(r'(?:src|href)=["\']https?://', html_doc, re.IGNORECASE))
        self.assertNotIn("sdl.commerce.orders", html_doc)
        self.assertNotIn("customers_scd2", html_doc)
        self.assertNotIn("alice@example.org", html_doc)

    def test_18_in_process_inspector_cli_validate_simulate_and_export(self) -> None:
        val_proc = subprocess.run(
            [sys.executable, "-m", "poc.inspector", "validate"],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
            check=True,
        )
        val_json = json.loads(val_proc.stdout)
        self.assertTrue(val_json["valid"])
        self.assertTrue(val_json["gs1SelfTestOk"])

        sim_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "poc.inspector",
                "simulate",
                "--entity",
                "Order",
                "--actor-id",
                "ci-agent",
                "--tenant-id",
                "tenant-sim",
            ],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
            check=True,
        )
        sim_json = json.loads(sim_proc.stdout)
        self.assertEqual(sim_json["networkSocketsOpened"], 0)
        rows = sim_json["queryResponse"]["result"]["structuredContent"]["rows"]
        self.assertEqual(rows[0]["customerEmail"], "***REDACTED***")

        with tempfile.TemporaryDirectory() as tmp_dir:
            out_html = Path(tmp_dir) / "explorer.html"
            exp_proc = subprocess.run(
                [sys.executable, "-m", "poc.inspector", "export-html", "--output", str(out_html)],
                capture_output=True,
                text=True,
                cwd=str(ROOT),
                check=True,
            )
            exp_json = json.loads(exp_proc.stdout)
            self.assertTrue(exp_json["zeroRow"])
            self.assertTrue(out_html.is_file())

    def test_19_release_zero_risk_gates_license_no_npm_no_sockets_and_zero_fingerprint(self) -> None:
        # GATE-L1: Explicit MIT LICENSE present at repository root
        license_path = ROOT / "LICENSE"
        self.assertTrue(license_path.is_file(), "Missing root LICENSE file")
        license_text = license_path.read_text(encoding="utf-8")
        self.assertIn("MIT License", license_text)
        self.assertIn("Permission is hereby granted, free of charge", license_text)

        # GATE-T2: Zero npm / Node supply-chain files in repository
        self.assertFalse((ROOT / "package.json").exists())
        self.assertFalse((ROOT / "node_modules").exists())
        self.assertEqual(list(ROOT.rglob("package.json")), [])

        # GATE-T3: AST verification that no poc/*.py module imports network server libraries
        forbidden_net_modules = {
            "http",
            "http.server",
            "socket",
            "socketserver",
            "fastapi",
            "flask",
            "uvicorn",
            "websockets",
            "aiohttp",
        }
        for py_file in (ROOT / "poc").glob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertNotIn(top, forbidden_net_modules, f"Forbidden network import in {py_file.name}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".")[0]
                    self.assertNotIn(top, forbidden_net_modules, f"Forbidden network import in {py_file.name}")

        # GATE-T5: Zero-knowledge SHA-256 fingerprint scan across all text files in repository
        blocked_token_digests = {
            "0b21a774d889990604618907",
            "1aa5eea4627b03cad2db5c03",
            "1dd8155f444d87bd757b9d37",
            "26cc74d56262ae5de926dbb9",
            "2a2ac10a4f0ded32bd0a3723",
            "3f849eb4c5300eeba4a9b995",
            "4073371f24fb2c57cac2349c",
            "58cf8b5b8c83e68c4c8a175b",
            "63f7984aa9bc955664613e6a",
            "6d239173e2e864a9c6b1aa59",
            "7177a92ce5e738ca6984a53b",
            "7d31ea3039788dc213719950",
            "9270a0c09e2a4cb6c9d7c8fe",
            "9b9f3e01f73a795d01c4320f",
            "ccb2994feda4f0d9f6eebc77",
            "cf8bb4c25d1fa19b30acef22",
            "cf9f9d149e0ce1942b8ffcdb",
            "cfb4f8efa654b407f1b4abfd",
            "d6235b90097f119d60655423",
            "dcf2c60441667138f379270e",
        }
        word_re = re.compile(r"[A-Za-z0-9_]{4,}")
        for path in ROOT.rglob("*"):
            if not path.is_file() or ".git" in path.parts or "__pycache__" in path.parts:
                continue
            if path.suffix.lower() in {".jpg", ".jpeg", ".png", ".gif", ".pdf", ".pyc"}:
                continue
            text = path.read_text(encoding="utf-8")
            for token in set(word_re.findall(text)):
                digest = hashlib.sha256(token.lower().encode("utf-8")).hexdigest()[:24]
                self.assertNotIn(
                    digest,
                    blocked_token_digests,
                    f"Restricted internal identifier fingerprint detected in {path.relative_to(ROOT)}",
                )


if __name__ == "__main__":
    unittest.main()
