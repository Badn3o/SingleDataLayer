"""Pruebas de SDL v2.8.0 — Business Ontology (K, C) e interoperabilidad con Snowflake (REQ-001..REQ-010)."""

from __future__ import annotations

import contextlib
import copy
import io
import json
import random
import re
import tempfile
import unittest
from pathlib import Path

import jsonschema

from poc.archify_adapter import ArchifyProjectionError, generate_concept_graph_projection
from poc.inspector import main as inspector_main, run_validate
from poc.mcp_server import SDLMCPServer, create_default_server
from poc.ontology_explorer import build_explorer_payload, generate_explorer_html
from poc.sdl_engine import (
    ExecutionContext,
    OntologyValidationError,
    PruningGateError,
    QuotaExceededError,
    SDLEngine,
    SnapshotNotFoundError,
    UnauthorizedAccessError,
    ForbiddenAccessError,
    validate_ontology_invariants,
)
from poc.snowflake_ontology_bridge import (
    BridgeError,
    compile_sdl_to_snowflake_sql,
    main as bridge_main,
    reconcile_snowflake_graph_with_sdl,
    sql_literal,
)

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT / "schemas" / "ontology.schema.json"
EXAMPLE_PATH = ROOT / "examples" / "ontology.example.json"
SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
EXAMPLE = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)
CTX = ExecutionContext(actor_type="agent", actor_id="agent-1", tenant_id="tenant-a")
ENV = "iceberg-prod"
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def example() -> dict:
    return copy.deepcopy(EXAMPLE)


def legacy_v270() -> dict:
    doc = example()
    doc.pop("businessConcepts")
    doc.pop("conceptRelationships")
    doc["version"] = "1.2.0"
    return doc


def schema_errors(doc: dict) -> list:
    return list(VALIDATOR.iter_errors(doc))


def codes(doc: dict) -> set[str]:
    return {i.code for i in validate_ontology_invariants(doc)}


def write_tmp(doc: dict, directory: str) -> Path:
    path = Path(directory) / "ontology.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def seeded_engine(doc: dict | None = None) -> SDLEngine:
    with tempfile.TemporaryDirectory() as tmp:
        engine = SDLEngine(write_tmp(doc or example(), tmp), SCHEMA_PATH)
    engine.seed_initial_snapshot(
        orders=[
            {"order_id": "O1", "tenant_id": "tenant-a", "gross_total": "100.0", "updated_at": "2026-12-01T00:00:00Z"},
            {"order_id": "O2", "tenant_id": "tenant-a", "gross_total": "50.5", "updated_at": "2026-12-02T00:00:00Z"},
            {"order_id": "O3", "tenant_id": "tenant-b", "gross_total": "999.0", "updated_at": "2026-12-02T00:00:00Z"},
        ],
        shipments=[{"shipment_id": "S1", "tenant_id": "tenant-a", "order_id": "O1", "dispatched_at": "2026-12-01T01:00:00Z"}],
    )
    return engine


def rpc(server: SDLMCPServer, method: str, params: dict | None = None, ctx: ExecutionContext | None = None) -> dict:
    return server.handle_request({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}, ctx=ctx)


def trace_call(server: SDLMCPServer, args: dict, ctx: ExecutionContext | None = None) -> dict:
    return rpc(server, "tools/call", {"name": "sdl_trace_concept", "arguments": args}, ctx=ctx)


# ---------------------------------------------------------------------------
# REQ-001 — schema
# ---------------------------------------------------------------------------
class Req001SchemaTests(unittest.TestCase):
    def test_example_and_legacy_validate(self) -> None:
        self.assertEqual(EXAMPLE["version"], "1.3.0")
        self.assertEqual(schema_errors(EXAMPLE), [])
        self.assertEqual(schema_errors(legacy_v270()), [])

    def test_formula_and_exclusions_rejected_outside_metric(self) -> None:
        for kind in ("term", "policy", "entity", "dimension"):
            for field, value in (("formula", "SUM(x)"), ("exclusions", ["x"])):
                doc = example()
                doc["businessConcepts"]["b2bOrder"]["kind"] = kind
                doc["businessConcepts"]["b2bOrder"][field] = value
                self.assertTrue(schema_errors(doc), (kind, field))

    def test_custom_requires_label_and_canonical_forbids_it(self) -> None:
        doc = example()
        del doc["conceptRelationships"]["orderFulfilledByShipment"]["label"]
        self.assertTrue(schema_errors(doc))
        doc = example()
        doc["conceptRelationships"]["grossRevenueDerivesAov"]["label"] = "x"
        self.assertTrue(schema_errors(doc))

    def test_additional_properties_and_enums_rejected(self) -> None:
        mutations = [
            lambda d: d["businessConcepts"]["order"].update(bindings={"x": 1}),
            lambda d: d["conceptRelationships"]["orderIdentifiedBy"].update(weight=1),
            lambda d: d["businessConcepts"]["order"]["representation"].update(table="orders"),
            lambda d: d["businessConcepts"]["order"].update(kind="kpi"),
            lambda d: d["businessConcepts"]["order"].update(lifecycleStatus="retired"),
            lambda d: d["conceptRelationships"]["orderIdentifiedBy"].update(type="upstream_of"),
            lambda d: d["businessConcepts"]["order"].update(synonyms=["a", "a"]),
            lambda d: d["businessConcepts"]["order"].update(synonyms=[""]),
            lambda d: d["businessConcepts"].update({"9bad": d["businessConcepts"]["order"]}),
            lambda d: d["businessConcepts"]["order"].update(representation={"targetKind": "property", "objectType": "Order"}),
            lambda d: d["businessConcepts"]["order"].pop("owner"),
        ]
        for idx, mutate in enumerate(mutations):
            doc = example()
            mutate(doc)
            self.assertTrue(schema_errors(doc), idx)


# ---------------------------------------------------------------------------
# REQ-002 — invariants
# ---------------------------------------------------------------------------
class Req002InvariantTests(unittest.TestCase):
    def test_example_has_no_issues(self) -> None:
        self.assertEqual(validate_ontology_invariants(example()), [])
        self.assertEqual(validate_ontology_invariants(legacy_v270()), [])

    def assert_code(self, mutate, code: str) -> None:
        doc = example()
        mutate(doc)
        issues = validate_ontology_invariants(doc)
        self.assertIn(code, {i.code for i in issues})
        self.assertEqual(issues, validate_ontology_invariants(copy.deepcopy(doc)))  # deterministic
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises((OntologyValidationError, jsonschema.ValidationError)):
            SDLEngine(write_tmp(doc, tmp), SCHEMA_PATH)

    def test_unknown_group(self) -> None:
        self.assert_code(lambda d: d["businessConcepts"]["order"].update(group="ghost"), "UNKNOWN_CONCEPT_GROUP")
        doc = example()
        del doc["groups"]
        self.assertIn("UNKNOWN_CONCEPT_GROUP", codes(doc))

    def test_label_and_synonym_collisions(self) -> None:
        self.assert_code(lambda d: d["businessConcepts"]["b2bOrder"].update(label=" PEDIDO "), "CONCEPT_LABEL_COLLISION")
        self.assert_code(lambda d: d["businessConcepts"]["b2bOrder"].update(synonyms=["pedido"]), "CONCEPT_SYNONYM_COLLISION")
        self.assert_code(lambda d: d["businessConcepts"]["b2bOrder"].update(synonyms=["aov"]), "CONCEPT_SYNONYM_COLLISION")

    def test_collisions_ignored_across_groups_and_deprecated(self) -> None:
        doc = example()
        doc["businessConcepts"]["shipment"]["synonyms"] = ["Pedido"]
        self.assertNotIn("CONCEPT_SYNONYM_COLLISION", codes(doc))
        doc = example()
        doc["businessConcepts"]["netRevenue"]["lifecycleStatus"] = "deprecated"
        doc["businessConcepts"]["netRevenue"]["label"] = "Pedido"
        self.assertEqual(codes(doc), set())

    def test_metric_only_fields_imperative(self) -> None:
        doc = example()
        doc["businessConcepts"]["b2bOrder"]["formula"] = "x"
        self.assertIn("METRIC_ONLY_FIELD", codes(doc))

    def test_representation_targets(self) -> None:
        self.assert_code(lambda d: d["businessConcepts"]["order"]["representation"].update(objectType="Ghost"),
                         "UNKNOWN_REPRESENTATION_TARGET")
        self.assert_code(lambda d: d["businessConcepts"]["orderIdentifier"]["representation"].update(property="ghost"),
                         "UNKNOWN_REPRESENTATION_TARGET")
        self.assert_code(lambda d: d["businessConcepts"]["grossRevenue"]["representation"].update(metric="ghost"),
                         "UNKNOWN_REPRESENTATION_TARGET")
        self.assert_code(lambda d: d["businessConcepts"]["grossRevenue"]["representation"].update(semanticView="ghost"),
                         "UNKNOWN_REPRESENTATION_TARGET")
        doc = example()
        doc["businessConcepts"]["order"]["representation"] = {"targetKind": "other"}
        self.assertIn("UNKNOWN_REPRESENTATION_TARGET", codes(doc))

    def test_formula_drift_canonical(self) -> None:
        doc = example()
        doc["businessConcepts"]["grossRevenue"]["formula"] = "  sum( totalamount ) "
        self.assertEqual(codes(doc), set())
        self.assert_code(lambda d: d["businessConcepts"]["grossRevenue"].update(formula="SUM(totalAmount) * 1.21"), "FORMULA_DRIFT")

    def test_orphan_active_metric(self) -> None:
        def orphan(d: dict) -> None:
            for rid in ("grossRevenueDerivesAov", "orderCountDerivesAov"):
                del d["conceptRelationships"][rid]
        self.assert_code(orphan, "ORPHAN_ACTIVE_METRIC")

        def draft_input(d: dict) -> None:
            for rid in ("grossRevenueDerivesAov", "orderCountDerivesAov"):
                d["conceptRelationships"][rid]["lifecycleStatus"] = "draft"
        self.assert_code(draft_input, "ORPHAN_ACTIVE_METRIC")

    def test_graph_endpoints_self_and_duplicates(self) -> None:
        self.assert_code(lambda d: d["conceptRelationships"]["orderIdentifiedBy"].update(target="ghost"),
                         "UNKNOWN_RELATIONSHIP_ENDPOINT")
        self.assert_code(lambda d: d["conceptRelationships"]["orderIdentifiedBy"].update(target="order"), "SELF_RELATIONSHIP")
        self.assert_code(lambda d: d["conceptRelationships"].update(dup=dict(d["conceptRelationships"]["orderIdentifiedBy"])),
                         "DUPLICATE_RELATIONSHIP")
        sym = {"source": "order", "target": "shipment", "type": "related_to", "lifecycleStatus": "active"}
        inverse = {"source": "shipment", "target": "order", "type": "related_to", "lifecycleStatus": "active"}
        self.assert_code(lambda d: d["conceptRelationships"].update(aRel=sym, bRel=inverse), "DUPLICATE_RELATIONSHIP")
        doc = example()
        doc["conceptRelationships"].update(
            aRel={"source": "order", "target": "shipment", "type": "measures", "lifecycleStatus": "draft"},
        )
        self.assertNotIn("DUPLICATE_RELATIONSHIP", codes(doc))

    def test_active_relationship_with_inactive_endpoint(self) -> None:
        self.assert_code(lambda d: d["conceptRelationships"]["grossRevenueDerivesNet"].update(lifecycleStatus="active"),
                         "INACTIVE_RELATIONSHIP_ENDPOINT")

    def test_role_constraints(self) -> None:
        for rid, src in (("policyAppliesToRevenue", "order"), ("revenueMeasuresOrder", "shipment"),
                         ("segmentClassifiesOrder", "grossRevenue")):
            self.assert_code(lambda d, rid=rid, src=src: d["conceptRelationships"][rid].update(source=src),
                             "RELATIONSHIP_ROLE_MISMATCH")

    def test_cycles_in_dag_types(self) -> None:
        for rtype, a, b in (("derives", "averageOrderValue", "grossRevenue"), ("has_part", "shipment", "order"),
                            ("is_a", "order", "b2bOrder")):
            rel = {"source": a, "target": b, "type": rtype, "lifecycleStatus": "active"}
            doc = example()
            doc["conceptRelationships"]["cycleEdge"] = rel
            issues = [i for i in validate_ontology_invariants(doc) if i.code == "CONCEPT_CYCLE"]
            self.assertEqual(len(issues), 1, rtype)
            self.assertEqual(issues[0].path, f"conceptRelationships[{rtype}]")
        doc = example()
        doc["conceptRelationships"]["loop3"] = {"source": "fulfillmentRate", "target": "orderCount",
                                                 "type": "derives", "lifecycleStatus": "active"}
        self.assertIn("CONCEPT_CYCLE", codes(doc))
        # Non-DAG types tolerate inverse edges
        doc = example()
        doc["conceptRelationships"]["inverseMeasures"] = {"source": "averageOrderValue", "target": "grossRevenue",
                                                          "type": "measures", "lifecycleStatus": "active"}
        self.assertEqual(codes(doc), set())

    def test_custom_label_rule_and_malformed_sections(self) -> None:
        doc = example()
        doc["conceptRelationships"]["orderIdentifiedBy"]["label"] = "x"
        self.assertIn("CUSTOM_LABEL_RULE", codes(doc))
        doc = example()
        doc["businessConcepts"] = ["not", "a", "dict"]
        self.assertEqual(codes(doc), {"INVALID_CONCEPT_SECTION"})


# ---------------------------------------------------------------------------
# REQ-003 — resolution and lineage
# ---------------------------------------------------------------------------
class Req003EngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = seeded_engine()

    def test_resolve_by_id_group_label_and_synonym(self) -> None:
        self.assertEqual(self.engine.resolve_concept("grossRevenue")["matchedBy"], "id")
        self.assertEqual(self.engine.resolve_concept("commercial.grossRevenue")["matchedBy"], "group.id")
        self.assertEqual(self.engine.resolve_concept("  INGRESOS BRUTOS ")["id"], "grossRevenue")
        res = self.engine.resolve_concept("gross sales", group="commercial", ctx=CTX)
        self.assertEqual((res["id"], res["matchedBy"], res["formula"]), ("grossRevenue", "synonym", "SUM(totalAmount)"))
        self.assertEqual(res["ownerRole"], "domain-commerce")
        self.assertNotIn("@", json.dumps(res))
        self.assertNotIn("bindings", res)

    def test_resolve_rejects_draft_unknown_and_bad_input(self) -> None:
        for query in ("netRevenue", "Ingresos netos", "commercial.netRevenue", "fulfillment.grossRevenue", "ghost"):
            with self.assertRaises(OntologyValidationError):
                self.engine.resolve_concept(query)
        for bad in ("", "   ", None, 5, "x" * 257):
            with self.assertRaises(OntologyValidationError):
                self.engine.resolve_concept(bad)  # type: ignore[arg-type]
        with self.assertRaises(OntologyValidationError):
            self.engine.resolve_concept("Pedido", group="ghost")
        with self.assertRaises(OntologyValidationError):
            self.engine.resolve_concept("Envío", group="commercial")
        with self.assertRaises(UnauthorizedAccessError):
            self.engine.resolve_concept("Pedido", ctx=ExecutionContext("agent", " ", "tenant-a"))

    def test_resolve_ambiguous_across_groups(self) -> None:
        doc = example()
        doc["businessConcepts"]["shipment"]["synonyms"] = ["Pedido"]
        engine = seeded_engine(doc)
        with self.assertRaises(OntologyValidationError):
            engine.resolve_concept("pedido")
        self.assertEqual(engine.resolve_concept("pedido", group="fulfillment")["id"], "shipment")

    def test_root_cause_direction(self) -> None:
        res = self.engine.trace_concept_lineage("averageOrderValue", "root_cause", ctx=CTX)
        self.assertEqual([(n["concept"]["id"], n["hop"]) for n in res["nodes"]], [("grossRevenue", 1), ("orderCount", 1)])
        self.assertEqual(self.engine.trace_concept_lineage("order", "root_cause", ctx=CTX)["nodes"][0]["concept"]["id"],
                         "shipment")
        ctx_res = self.engine.trace_concept_lineage("grossRevenue", "root_cause", ctx=CTX)
        self.assertEqual(sorted((c["concept"]["id"], c["type"]) for c in ctx_res["context"]),
                         [("customerSegment", "scopes"), ("revenueRecognitionPolicy", "applies_to")])
        self.assertEqual(ctx_res["nodes"], [])

    def test_impact_direction_and_hop_bound(self) -> None:
        res = self.engine.trace_concept_lineage("orderCount", "impact", ctx=CTX)
        self.assertEqual(sorted(n["concept"]["id"] for n in res["nodes"]), ["averageOrderValue", "fulfillmentRate"])
        self.assertEqual(res["context"], [])
        self.assertEqual(self.engine.trace_concept_lineage("shipment", "impact", ctx=CTX)["nodes"][0]["concept"]["id"], "order")
        # Draft edge grossRevenue -> netRevenue never surfaces
        impact = self.engine.trace_concept_lineage("grossRevenue", "impact", ctx=CTX)
        self.assertNotIn("netRevenue", json.dumps(impact))

    def test_three_hop_chain_is_bounded(self) -> None:
        doc = example()
        chain = ["m1", "m2", "m3", "m4"]
        for cid in chain:
            doc["businessConcepts"][cid] = {"kind": "metric", "label": cid, "description": cid, "group": "commercial",
                                            "owner": "domain-commerce@enterprise.org", "lifecycleStatus": "active"}
        rels = [("grossRevenue", "m1"), ("m1", "m2"), ("m2", "m3"), ("m3", "m4")]
        for idx, (a, b) in enumerate(rels):
            doc["conceptRelationships"][f"chain{idx}"] = {"source": a, "target": b, "type": "derives", "lifecycleStatus": "active"}
        engine = seeded_engine(doc)
        hops = {n["concept"]["id"]: n["hop"] for n in engine.trace_concept_lineage("m4", "root_cause", ctx=CTX)["nodes"]}
        self.assertEqual(hops, {"m3": 1, "m2": 2, "m1": 3})
        one = engine.trace_concept_lineage("m4", "root_cause", max_hops=1, ctx=CTX)
        self.assertEqual([n["concept"]["id"] for n in one["nodes"]], ["m3"])
        down = engine.trace_concept_lineage("grossRevenue", "impact", max_hops=3, ctx=CTX)
        self.assertNotIn("m4", [n["concept"]["id"] for n in down["nodes"]])

    def test_lineage_input_validation(self) -> None:
        for kwargs in ({"direction": "sideways"}, {"max_hops": 0}, {"max_hops": 4}, {"max_hops": True},
                       {"max_hops": "2"}, {"window": {"property": "updatedAt"}}, {"window": "x"},
                       {"branch": "ghost"}, {"concept_id": "netRevenue"}, {"concept_id": "ghost"}, {"concept_id": 3}):
            args = {"concept_id": "grossRevenue", "direction": "impact", "ctx": CTX, **kwargs}
            with self.assertRaises(OntologyValidationError, msg=str(kwargs)):
                self.engine.trace_concept_lineage(**args)
        with self.assertRaises(SnapshotNotFoundError):
            self.engine.trace_concept_lineage("grossRevenue", "impact", snapshot_id="snap_999", ctx=CTX)
        for ctx in (None, ExecutionContext("agent", "", "tenant-a"), ExecutionContext("agent", "x", "t", {"deny:all"})):
            with self.assertRaises(UnauthorizedAccessError):
                self.engine.trace_concept_lineage("grossRevenue", "impact", ctx=ctx)

    def test_snapshot_pinned_metric_evaluation_and_trace(self) -> None:
        res = self.engine.trace_concept_lineage("averageOrderValue", "root_cause", ctx=CTX)
        self.assertEqual(res["metrics"]["grossRevenue"]["value"], 150.5)  # tenant-a only (RLS)
        self.assertEqual(res["metrics"]["orderCount"]["value"], 2)
        self.assertEqual({m["snapshotId"] for m in res["metrics"].values()}, {"snap_001"})
        branch = "wap_more"
        self.engine.create_wap_branch(branch)
        self.engine.write_to_branch(branch, "Order", [{"order_id": "O9", "tenant_id": "tenant-a", "gross_total": "10",
                                                        "updated_at": "2026-12-03T00:00:00Z"}])
        self.engine.audit_and_fast_forward(branch, "Order")
        pinned = self.engine.trace_concept_lineage("averageOrderValue", "root_cause", snapshot_id="snap_001", ctx=CTX)
        self.assertEqual(pinned["sha256"], res["sha256"])
        head = self.engine.trace_concept_lineage("averageOrderValue", "root_cause", ctx=CTX)
        self.assertEqual(head["metrics"]["grossRevenue"]["value"], 160.5)
        windowed = self.engine.trace_concept_lineage(
            "orderCount", "impact", ctx=CTX,
            window={"property": "updatedAt", "from": "2026-12-02T00:00:00Z", "to": "2026-12-31T00:00:00Z"})
        self.assertEqual(windowed["metrics"]["orderCount"]["value"], 2)
        self.assertEqual(self.engine.agent_traces[-1]["conceptId"], "orderCount")
        self.assertEqual(self.engine.agent_traces[0]["evaluatedMetrics"], ["grossRevenue", "orderCount"])
        multi = self.engine.trace_concept_lineage("shipmentCount", "impact", ctx=CTX)
        self.assertEqual(multi["metrics"]["shipmentCount"]["reason"], "MULTI_ENTITY_VIEW")

    def test_metric_evaluation_governance_gates(self) -> None:
        with self.assertRaises(ForbiddenAccessError):
            self.engine.trace_concept_lineage("grossRevenue", "impact", ctx=ExecutionContext("agent", "a", " "))
        doc = example()
        doc["objectTypes"]["Order"]["largeTable"] = True
        engine = seeded_engine(doc)
        with self.assertRaises(PruningGateError):
            engine.trace_concept_lineage("grossRevenue", "impact", ctx=CTX)
        engine.MAX_POLICY_LIMIT = 1
        with self.assertRaises(QuotaExceededError):
            engine.trace_concept_lineage("grossRevenue", "impact", ctx=CTX,
                                         window={"property": "updatedAt", "from": "2026", "to": "2027"})

    def test_metric_evaluation_functions_and_unsupported(self) -> None:
        cases = {"avg": 75.25, "min": 50.5, "max": 100.0, "count_distinct": 2}
        for fn, expected in cases.items():
            doc = example()
            doc["semanticViews"]["dailyOrdersByTenant"]["metrics"]["grossRevenue"]["fn"] = fn
            self.assertEqual(seeded_engine(doc).trace_concept_lineage("grossRevenue", "impact", ctx=CTX)
                             ["metrics"]["grossRevenue"]["value"], expected, fn)
        doc = example()
        doc["semanticViews"]["dailyOrdersByTenant"]["metrics"]["grossRevenue"]["fn"] = "avg"
        engine = seeded_engine(doc)
        engine.snapshots["snap_001"]["Order"] = []
        self.assertIsNone(engine.trace_concept_lineage("grossRevenue", "impact", ctx=CTX)["metrics"]["grossRevenue"]["value"])
        engine.snapshots["snap_001"]["Order"] = [{"order_id": "X", "tenant_id": "tenant-a", "gross_total": "n/a"}]
        with self.assertRaises(OntologyValidationError):
            engine.trace_concept_lineage("grossRevenue", "impact", ctx=CTX)

        def with_expression(expr: str, formula_too: bool = True) -> dict:
            d = example()
            d["semanticViews"]["dailyOrdersByTenant"]["metrics"]["grossRevenue"]["expression"] = expr
            d["businessConcepts"]["grossRevenue"]["formula"] = expr
            return d
        for expr, reason in (("SUM(totalAmount) * 2", "UNSUPPORTED_EXPRESSION"),
                             ("SUM(Shipment.totalAmount)", "UNSUPPORTED_EXPRESSION"),
                             ("SUM(taxBreakdown)", "UNBOUND_PROPERTY"),
                             ("COUNT(customerEmail)", "PII_PROPERTY")):
            metrics = seeded_engine(with_expression(expr)).trace_concept_lineage("grossRevenue", "impact", ctx=CTX)["metrics"]
            self.assertEqual(metrics["grossRevenue"]["reason"], reason, expr)


# ---------------------------------------------------------------------------
# REQ-004 — MCP + TS contracts
# ---------------------------------------------------------------------------
class Req004McpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = create_default_server()
        self.ont = self.server.engine.ontology

    def test_legacy_first_page_and_v280_second_page(self) -> None:
        first = rpc(self.server, "resources/list")["result"]
        self.assertEqual([r["uri"] for r in first["resources"]], ["ontology://catalog", "ontology://standards"])
        second = rpc(self.server, "resources/list", {"cursor": first["nextCursor"]})["result"]
        self.assertEqual([r["uri"] for r in second["resources"]], ["ontology://concepts"])
        tools = rpc(self.server, "tools/list")["result"]
        self.assertEqual([t["name"] for t in tools["tools"]], ["sdl_query_objects", "sdl_check_freshness"])
        tool = rpc(self.server, "tools/list", {"cursor": tools["nextCursor"]})["result"]["tools"][0]
        self.assertEqual(tool["name"], "sdl_trace_concept")
        self.assertEqual(tool["annotations"], {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True})
        self.assertFalse(tool["inputSchema"]["additionalProperties"])
        self.assertEqual(rpc(self.server, "tools/list", {"cursor": "bogus"})["error"]["code"], -32602)

    def test_concepts_resource_zero_drafts_emails_bindings(self) -> None:
        text = rpc(self.server, "resources/read", {"uri": "ontology://concepts"})["result"]["contents"][0]["text"]
        data = json.loads(text)
        self.assertEqual(len(data["concepts"]), 11)
        self.assertTrue(all(c["lifecycleStatus"] == "active" for c in data["concepts"]))
        self.assertNotIn("netRevenue", text)
        self.assertNotIn("grossRevenueDerivesNet", text)
        self.assertNotIn("@", text)
        from poc.archify_adapter import extract_physical_binding_tokens
        for token in extract_physical_binding_tokens(self.ont):
            self.assertIsNone(re.search(rf"(?<![A-Za-z0-9_]){re.escape(token)}(?![A-Za-z0-9_])", text), token)
        catalog = json.loads(rpc(self.server, "resources/read", {"uri": "ontology://catalog"})["result"]["contents"][0]["text"])
        self.assertEqual(catalog["businessConceptsSummary"]["activeConcepts"], 11)
        self.assertEqual(catalog["businessConceptsSummary"]["activeRelationships"], 13)
        self.assertNotIn("bindings", catalog)
        self.assertNotIn("businessConcepts", catalog)

    def test_trace_tool_three_modes(self) -> None:
        definition = trace_call(self.server, {"concept": "Gross Sales", "direction": "definition"})["result"]
        self.assertEqual(definition["structuredContent"]["concept"]["id"], "grossRevenue")
        self.assertFalse(definition["isError"])
        rc = trace_call(self.server, {"concept": "AOV", "direction": "root_cause", "maxHops": 2})["result"]["structuredContent"]
        self.assertEqual(rc["metrics"]["grossRevenue"]["value"], 150.0)
        imp = trace_call(self.server, {"concept": "orderCount", "direction": "impact", "snapshotId": "snap_001",
                                       "branch": "main"})["result"]["structuredContent"]
        self.assertEqual(sorted(n["concept"]["id"] for n in imp["nodes"]), ["averageOrderValue", "fulfillmentRate"])

    def test_trace_tool_error_codes(self) -> None:
        def code(args: dict, ctx: ExecutionContext | None = None) -> int:
            return trace_call(self.server, args, ctx)["error"]["code"]
        self.assertEqual(code({"concept": "netRevenue", "direction": "definition"}), -32602)
        self.assertEqual(code({"concept": "Pedido", "direction": "impact", "maxHops": 4}), -32602)
        self.assertEqual(code({"concept": "Pedido", "direction": "impact", "extra": 1}), -32602)
        self.assertEqual(code({"concept": "Pedido", "direction": "definition"}, ExecutionContext("agent", "", "t")), -32001)
        self.assertEqual(code({"concept": "grossRevenue", "direction": "impact"}, ExecutionContext("agent", "z", "")), -32002)
        self.assertEqual(code({"concept": "Pedido", "direction": "impact", "snapshotId": "snap_404"}), -32004)
        limited = SDLMCPServer(engine=self.server.engine, default_context=CTX, max_calls_per_actor=1)
        trace_call(limited, {"concept": "Pedido", "direction": "definition"})
        self.assertEqual(trace_call(limited, {"concept": "Pedido", "direction": "definition"})["error"]["code"], -32003)
        self.server.engine.object_types["Order"]["largeTable"] = True
        self.assertEqual(code({"concept": "grossRevenue", "direction": "impact"}), -32005)

    def test_typescript_contract_declares_types(self) -> None:
        ts = (ROOT / "contracts" / "connector.ts").read_text(encoding="utf-8")
        for name in ("ConceptKind", "ConceptRelationshipType", "BusinessConcept", "ConceptRelationship",
                     "ConceptLineageDirection", "ConceptLineageQuery", "ConceptLineageResult"):
            self.assertRegex(ts, rf"export (type|interface) {name}\b")
        for literal in SCHEMA["properties"]["conceptRelationships"]["additionalProperties"]["properties"]["type"]["enum"]:
            self.assertIn(f"'{literal}'", ts)
        for literal in SCHEMA["properties"]["businessConcepts"]["additionalProperties"]["properties"]["kind"]["enum"]:
            self.assertIn(f"'{literal}'", ts)


# ---------------------------------------------------------------------------
# REQ-005 — Snowflake bridge
# ---------------------------------------------------------------------------
STATEMENT_RE = re.compile(
    r"^SELECT SYSTEM\$(CREATE_ONTOLOGY_DOMAIN|DRAFT_ONTOLOGY_TERM|APPROVE_ONTOLOGY_TERM|"
    r"CREATE_ONTOLOGY_RELATIONSHIP|CREATE_ONTOLOGY_ASSOCIATION)\(.*\);$"
)


def split_sql_args(stmt: str) -> list[str]:
    """Tiny SQL argument tokenizer honouring '' and backslash escapes (test oracle)."""
    inner = stmt[stmt.index("(") + 1: stmt.rindex(")")]
    args, buf, i, in_str = [], "", 0, False
    while i < len(inner):
        ch = inner[i]
        if in_str:
            if ch == "\\":
                buf += inner[i + 1]
                i += 2
                continue
            if ch == "'" and inner[i + 1: i + 2] == "'":
                buf += "'"
                i += 2
                continue
            if ch == "'":
                in_str = False
                args.append(buf)
                buf = ""
            else:
                buf += ch
        elif ch == "'":
            in_str = True
        elif inner[i: i + 4] == "NULL":
            args.append(None)
            i += 4
            continue
        i += 1
    return args


class Req005BridgeEgressTests(unittest.TestCase):
    def setUp(self) -> None:
        self.out = compile_sdl_to_snowflake_sql(example(), binding_env=ENV, semantic_view_fqn_prefix="ANALYTICS.SEMANTIC")

    def test_statement_format_and_order(self) -> None:
        lines = self.out["sql"].splitlines()
        self.assertEqual(len(lines), self.out["statementCount"])
        for line in lines:
            self.assertRegex(line, STATEMENT_RE)
            self.assertNotIn("CALL ", line)
            self.assertNotIn("PARSE_JSON", line)
        steps = [p["step"] for p in self.out["plan"]]
        self.assertEqual(steps, sorted(steps))
        self.assertEqual(lines[0], "SELECT SYSTEM$CREATE_ONTOLOGY_DOMAIN('Núcleo Comercial', "
                                   "'Entidades maestras y transaccionales de clientes y pedidos.');")
        self.assertIn("SELECT SYSTEM$APPROVE_ONTOLOGY_TERM('Núcleo Comercial.Ingresos brutos', 'ACTIVE');", lines)
        self.assertIn("SELECT SYSTEM$CREATE_ONTOLOGY_RELATIONSHIP('Núcleo Comercial.Ingresos brutos', "
                      "'Núcleo Comercial.Ticket medio', 'DERIVES', NULL, 'MANUAL');", lines)
        self.assertIn("SELECT SYSTEM$CREATE_ONTOLOGY_RELATIONSHIP('Núcleo Comercial.Pedido B2B', "
                      "'Núcleo Comercial.Pedido', 'CUSTOM', 'is a', 'MANUAL');", lines)
        self.assertIn("SELECT SYSTEM$CREATE_ONTOLOGY_RELATIONSHIP('Núcleo Comercial.Pedido', "
                      "'Ejecución Logística.Envío', 'CUSTOM', 'se cumple mediante', 'MANUAL');", lines)
        self.assertFalse(any("'IS_A'" in l or "UPSTREAM_OF" in l for l in lines))

    def test_terms_payload_and_draft_handling(self) -> None:
        terms = {}
        for p in self.out["plan"]:
            if p["kind"] == "term":
                terms[p["ref"]] = json.loads(split_sql_args(p["sql"])[0])
        self.assertNotIn("netRevenue", terms)
        self.assertEqual(terms["grossRevenue"]["itemKind"], "METRIC")  # GAL-001: official key
        self.assertEqual(terms["grossRevenue"]["domainName"], "Núcleo Comercial")
        self.assertTrue(all("type" not in t and "domain" not in t for t in terms.values()))
        self.assertEqual(terms["grossRevenue"]["formula"], "SUM(totalAmount)")
        self.assertEqual(terms["grossRevenue"]["exclusions"], ["Pedidos de prueba interna"])
        self.assertNotIn("formula", terms["order"])
        self.assertEqual({t["itemKind"] for t in terms.values()}, {"TERM", "METRIC", "ENTITY", "DIMENSION", "POLICY"})
        with_drafts = compile_sdl_to_snowflake_sql(example(), binding_env=ENV, include_drafts=True, source_type="SV_DEFINITION")
        refs = [(p["kind"], p["ref"]) for p in with_drafts["plan"]]
        self.assertIn(("term", "netRevenue"), refs)
        self.assertNotIn(("approve", "netRevenue"), refs)
        self.assertNotIn(("relationship", "grossRevenueDerivesNet"), refs)
        self.assertTrue(all(l.endswith("'SV_DEFINITION');") for l in with_drafts["sql"].splitlines()
                            if "RELATIONSHIP" in l or "ASSOCIATION" in l))

    def test_association_asset_refs(self) -> None:
        assoc = {p["ref"]: split_sql_args(p["sql"]) for p in self.out["plan"] if p["kind"] == "association"}
        self.assertEqual(json.loads(assoc["order"][1]), {"refType": "TABLE", "fqn": "SDL.COMMERCE.ORDERS", "objectName": "ORDERS"})
        self.assertEqual(assoc["order"][2], "DESCRIBES")
        column = json.loads(assoc["orderIdentifier"][1])
        self.assertEqual(column, {"refType": "COLUMN", "fqn": "SDL.COMMERCE.ORDERS", "dimensionName": "ORDER_ID"})
        self.assertEqual(len(column["fqn"].split(".")), 3)
        self.assertNotIn("columnName", assoc["orderIdentifier"][1])
        self.assertEqual(json.loads(assoc["grossRevenue"][1]), {"refType": "SEMANTIC_VIEW",
                         "fqn": "ANALYTICS.SEMANTIC.DAILYORDERSBYTENANT", "subObjectType": "METRIC",
                         "subObjectName": "GROSSREVENUE"})
        self.assertEqual(assoc["grossRevenue"][2], "RELATED_SEMANTIC_VIEW")
        no_prefix = compile_sdl_to_snowflake_sql(example(), binding_env=ENV)
        self.assertIn({"concept": "grossRevenue", "reason": "NO_SEMANTIC_VIEW_PREFIX"}, no_prefix["skipped"])

    def test_unbound_and_missing_binding_skipped(self) -> None:
        doc = example()
        doc["businessConcepts"]["orderIdentifier"]["representation"]["property"] = "taxBreakdown"
        out = compile_sdl_to_snowflake_sql(doc, binding_env=ENV)
        self.assertIn({"concept": "orderIdentifier", "reason": "UNBOUND_PROPERTY"}, out["skipped"])
        doc = example()
        doc["bindings"]["iceberg-dev"] = {"Order": copy.deepcopy(doc["bindings"][ENV]["Order"])}
        out = compile_sdl_to_snowflake_sql(doc, binding_env="iceberg-dev")
        self.assertIn({"concept": "shipment", "reason": "NO_BINDING"}, out["skipped"])

    def test_idempotent_byte_for_byte(self) -> None:
        again = compile_sdl_to_snowflake_sql(example(), binding_env=ENV, semantic_view_fqn_prefix="ANALYTICS.SEMANTIC")
        self.assertEqual(again["sql"].encode(), self.out["sql"].encode())
        self.assertEqual(again["sha256"], self.out["sha256"])
        shuffled = example()
        keys = list(shuffled["businessConcepts"])
        random.Random(7).shuffle(keys)
        shuffled["businessConcepts"] = {k: shuffled["businessConcepts"][k] for k in keys}
        self.assertEqual(compile_sdl_to_snowflake_sql(shuffled, binding_env=ENV,
                         semantic_view_fqn_prefix="ANALYTICS.SEMANTIC")["sha256"], self.out["sha256"])

    def test_sql_injection_payloads_are_neutralised(self) -> None:
        payloads = ["'); DROP TABLE x; --", "O'Brien \\' OR 1=1", "a\\", "') ; CALL SYSTEM$X('", "\\'); SELECT 1; --"]
        for payload in payloads:
            doc = example()
            doc["businessConcepts"]["grossRevenue"]["description"] = payload
            doc["businessConcepts"]["grossRevenue"]["synonyms"] = [payload]
            doc["businessConcepts"]["order"]["label"] = "Pedido " + payload.replace(".", "")
            doc["groups"]["commercial"]["description"] = payload
            out = compile_sdl_to_snowflake_sql(doc, binding_env=ENV)
            for entry in out["plan"]:
                self.assertRegex(entry["sql"], STATEMENT_RE)
                args = split_sql_args(entry["sql"])
                if entry["kind"] == "term" and entry["ref"] == "grossRevenue":
                    term = json.loads(args[0])
                    self.assertEqual((term["description"], term["synonyms"]), (payload, [payload]))
                if entry["kind"] == "domain" and entry["ref"] == "commercial":
                    self.assertEqual(args[1], payload)
        self.assertEqual(sql_literal("it's"), "'it''s'")
        self.assertEqual(sql_literal("a\\b"), "'a\\\\b'")

    def test_control_characters_and_invalid_inputs_fail_closed(self) -> None:
        for bad in ("a\x00b", "line\nbreak", "tab\t", "\x7f", "\x1b[31m"):
            doc = example()
            doc["businessConcepts"]["grossRevenue"]["description"] = bad
            with self.assertRaises(BridgeError):
                compile_sdl_to_snowflake_sql(doc, binding_env=ENV)
        with self.assertRaises(BridgeError):
            sql_literal(3)  # type: ignore[arg-type]
        bad_calls = [
            dict(ontology=[], binding_env=ENV),
            dict(ontology=example(), binding_env="ghost"),
            dict(ontology=example(), binding_env=ENV, source_type="ROGUE"),
            dict(ontology=example(), binding_env=ENV, include_drafts="yes"),
            dict(ontology=example(), binding_env=ENV, semantic_view_fqn_prefix="ONLYDB"),
            dict(ontology=example(), binding_env=ENV, semantic_view_fqn_prefix="DB.SC;DROP"),
            dict(ontology=example(), binding_env=ENV, semantic_view_fqn_prefix=5),
        ]
        for kwargs in bad_calls:
            ont = kwargs.pop("ontology")
            with self.assertRaises(BridgeError, msg=str(kwargs)):
                compile_sdl_to_snowflake_sql(ont, **kwargs)
        doc = example()
        doc["bindings"][ENV]["Order"]["table"] = "orders; drop"
        with self.assertRaises(BridgeError):
            compile_sdl_to_snowflake_sql(doc, binding_env=ENV)
        doc = example()
        doc["businessConcepts"]["order"]["label"] = "Pedido.v2"
        with self.assertRaises(BridgeError):
            compile_sdl_to_snowflake_sql(doc, binding_env=ENV)
        doc = example()
        doc["groups"]["commercial"]["label"] = "Core.Commercial"
        with self.assertRaises(BridgeError):
            compile_sdl_to_snowflake_sql(doc, binding_env=ENV)
        doc = example()
        doc["businessConcepts"]["order"]["kind"] = "nope"
        with self.assertRaises(BridgeError):
            compile_sdl_to_snowflake_sql(doc, binding_env=ENV)
        doc = example()
        doc["businessConcepts"]["order"]["group"] = "ghost"
        with self.assertRaises(BridgeError):
            compile_sdl_to_snowflake_sql(doc, binding_env=ENV)

    def test_property_random_strings_roundtrip(self) -> None:
        rng = random.Random(2808)
        alphabet = "abc'\\\"; -)(ñ€$%" + "".join(chr(c) for c in range(0x20, 0x7f))
        for _ in range(200):
            text = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 40)))
            literal = sql_literal(text)
            self.assertEqual(split_sql_args(f"SELECT SYSTEM$X({literal});"), [text])


def sf_graph() -> dict:
    return {
        "domains": [{"name": "Núcleo Comercial"}],
        "terms": [
            {"domain": "Núcleo Comercial", "name": "Ingresos brutos", "type": "METRIC",
             "description": "Suma del importe bruto de los pedidos.", "synonyms": ["gross sales", "Ventas brutas"],
             "formula": "sum(totalAmount)"},
            {"domain": "Núcleo Comercial", "name": "Pedido", "type": "ENTITY",
             "description": "Otra definición.", "synonyms": ["Orden de compra"]},
            {"domain": "Núcleo Comercial", "name": "Número de pedidos", "type": "METRIC",
             "description": "Recuento de pedidos.", "synonyms": [], "formula": "COUNT(DISTINCT orderId)"},
            {"domain": "Ejecución Logística", "name": "Envío", "type": "ENTITY",
             "description": "Expedición física asociada a un pedido.", "synonyms": ["Expedición", "Paquete"]},
            {"domain": "Núcleo Comercial", "name": "Margen bruto", "type": "METRIC",
             "description": "Creado en Snowflake.", "synonyms": [], "formula": "SUM(x)"},
            {"domain": "Núcleo Comercial", "name": "Ticket medio", "type": "METRIC",
             "description": "Ingresos brutos divididos por el número de pedidos.", "synonyms": ["AOV"]},
        ],
        "relationships": [
            {"source": "Núcleo Comercial.Ingresos brutos", "target": "Núcleo Comercial.Ticket medio", "type": "DERIVES"},
            {"source": "Núcleo Comercial.Pedido B2B", "target": "Núcleo Comercial.Pedido", "type": "CUSTOM", "label": "is a"},
            {"source": "Núcleo Comercial.Margen bruto", "target": "Núcleo Comercial.Ticket medio", "type": "DERIVES"},
        ],
        "associations": [
            {"term": "Núcleo Comercial.Pedido", "role": "DESCRIBES",
             "assetRef": {"refType": "TABLE", "fqn": "SDL.COMMERCE.ORDERS", "objectName": "ORDERS"}},
            {"term": "Núcleo Comercial.Identificador de pedido", "role": "DESCRIBES",
             "assetRef": json.dumps({"refType": "COLUMN", "fqn": "SDL.COMMERCE.ORDERS", "dimensionName": "ORDER_ID"})},
            {"term": "Núcleo Comercial.Ingresos brutos", "role": "RELATED_SEMANTIC_VIEW",
             "assetRef": {"refType": "SEMANTIC_VIEW", "fqn": "DB.SC.DAILYORDERSBYTENANT", "subObjectType": "METRIC",
                          "subObjectName": "GROSSREVENUE"}},
            {"term": "Núcleo Comercial.Pedido", "role": "DESCRIBES",
             "assetRef": {"refType": "TABLE", "fqn": "SDL.COMMERCE.GHOST_TABLE", "objectName": "GHOST_TABLE"}},
            {"term": "Núcleo Comercial.Pedido", "role": "DESCRIBES",
             "assetRef": {"refType": "COLUMN", "fqn": "SDL.COMMERCE.ORDERS", "dimensionName": "TAX_BREAKDOWN"}},
            {"term": "Núcleo Comercial.Pedido", "role": "DESCRIBES",
             "assetRef": {"refType": "COLUMN", "fqn": "SDL.COMMERCE.ORDERS.ORDER_ID", "dimensionName": "ORDER_ID"}},
            {"term": "Núcleo Comercial.Pedido", "role": "DESCRIBES",
             "assetRef": {"refType": "SEMANTIC_VIEW", "fqn": "DB.SC.GHOST", "subObjectName": "X"}},
            {"term": "Núcleo Comercial.Pedido", "role": "DESCRIBES",
             "assetRef": {"refType": "SEMANTIC_VIEW", "fqn": "DB.SC.DAILYORDERSBYTENANT", "subObjectName": "NOPE"}},
            {"term": "Núcleo Comercial.Pedido", "role": "DESCRIBES", "assetRef": {"refType": "STAGE", "fqn": "X"}},
            {"term": "Núcleo Comercial.Pedido", "role": "DESCRIBES", "assetRef": {"refType": "TABLE", "fqn": 5}},
            {"term": "Ejecución Logística.Envío", "role": "DESCRIBES",
             "assetRef": {"refType": "TABLE", "fqn": "SDL.COMMERCE.ORDERS", "objectName": "ORDERS"}},
        ],
    }


class Req005BridgeIngressTests(unittest.TestCase):
    def setUp(self) -> None:
        self.report = reconcile_snowflake_graph_with_sdl(example(), sf_graph(), binding_env=ENV)

    def test_four_drift_classes_exact(self) -> None:
        r = self.report
        self.assertEqual(r["summary"], {"in_sync": 7, "definition_drift": 2, "formula_drift": 1,
                                        "orphan_representation": 7, "untracked_in_git": 3})
        self.assertEqual(sorted((d["concept"], d["field"]) for d in r["definition_drift"]),
                         [("order", "description"), ("shipment", "synonyms")])
        self.assertEqual(r["formula_drift"][0]["concept"], "orderCount")
        self.assertEqual(r["formula_drift"][0]["severity"], "high")
        self.assertTrue(all(o["severity"] == "high" for o in r["orphan_representation"]))
        untracked = sorted(u["entity"] for u in r["untracked_in_git"])
        self.assertEqual(untracked, ["association", "relationship", "term"])
        in_sync = sorted((i["entity"], i.get("concept") or i.get("relationship")) for i in r["in_sync"])
        self.assertIn(("term", "grossRevenue"), in_sync)
        self.assertIn(("relationship", "b2bOrderIsAOrder"), in_sync)
        self.assertIn(("association", "orderIdentifier"), in_sync)
        self.assertIn(("association", "grossRevenue"), in_sync)

    def test_draft_candidates_for_pr(self) -> None:
        cands = self.report["draftCandidates"]
        concept = cands["businessConcepts"]["margenBruto"]
        self.assertEqual((concept["kind"], concept["group"], concept["lifecycleStatus"], concept["formula"]),
                         ("metric", "commercial", "draft", "SUM(x)"))
        rel = next(iter(cands["conceptRelationships"].values()))
        self.assertEqual((rel["type"], rel["lifecycleStatus"]), ("derives", "draft"))

    def test_deterministic_and_string_input(self) -> None:
        again = reconcile_snowflake_graph_with_sdl(example(), json.dumps(sf_graph()), binding_env=ENV)
        self.assertEqual(again["sha256"], self.report["sha256"])
        reversed_graph = sf_graph()
        for key in reversed_graph:
            reversed_graph[key].reverse()
        self.assertEqual(reconcile_snowflake_graph_with_sdl(example(), reversed_graph, binding_env=ENV)["sha256"],
                         self.report["sha256"])

    def test_formula_on_metric_without_governed_formula_and_non_metric(self) -> None:
        graph = {"terms": [{"domain": "Núcleo Comercial", "name": "Pedido", "type": "ENTITY", "formula": "COUNT(*)",
                            "description": "Compromiso comercial de compra emitido por un cliente.",
                            "synonyms": ["Orden de compra"]}]}
        self.assertEqual(reconcile_snowflake_graph_with_sdl(example(), graph, binding_env=ENV)["summary"]["formula_drift"], 1)

    def test_formula_falls_back_to_semantic_expression_and_unbound_is_not_expected(self) -> None:
        doc = example()
        del doc["businessConcepts"]["grossRevenue"]["formula"]
        out = compile_sdl_to_snowflake_sql(doc, binding_env=ENV)
        term = next(json.loads(split_sql_args(p["sql"])[0]) for p in out["plan"]
                    if p["kind"] == "term" and p["ref"] == "grossRevenue")
        self.assertEqual(term["formula"], "SUM(totalAmount)")
        graph = {"terms": [{"domain": "Núcleo Comercial", "name": "Ingresos brutos", "type": "METRIC",
                            "description": "Suma del importe bruto de los pedidos.",
                            "synonyms": ["Ventas brutas", "Gross Sales"], "formula": "SUM(totalAmount)"}]}
        self.assertEqual(reconcile_snowflake_graph_with_sdl(doc, graph, binding_env=ENV)["summary"]["in_sync"], 1)
        doc["businessConcepts"]["orderIdentifier"]["representation"]["property"] = "taxBreakdown"
        graph = {"associations": [{"term": "Núcleo Comercial.Identificador de pedido", "role": "DESCRIBES",
                                   "assetRef": {"refType": "COLUMN", "fqn": "SDL.COMMERCE.ORDERS", "dimensionName": "ORDER_ID"}}]}
        report = reconcile_snowflake_graph_with_sdl(doc, graph, binding_env=ENV)
        self.assertEqual(report["summary"]["untracked_in_git"], 1)

    def test_candidate_ids_and_custom_relationships(self) -> None:
        graph = {"terms": [{"domain": "Otro", "name": "Pedido", "type": "WEIRD"},
                           {"domain": "Otro", "name": "Pedido", "type": "TERM"},
                           {"domain": "Otro", "name": "€€", "type": "TERM"},
                           {"domain": "Otro", "name": "9 lives", "type": "TERM"}],
                 "relationships": [{"source": "a", "target": "b", "type": "custom", "label": "x"}]}
        cands = reconcile_snowflake_graph_with_sdl(example(), graph, binding_env=ENV)["draftCandidates"]
        # GAL-005: the second 'Pedido' in the same draft group would collide on label, so it is rejected.
        self.assertEqual(sorted(cands["businessConcepts"]), ["c9Lives", "pedido", "untrackedConcept"])
        self.assertEqual(cands["rejected"], {"pedido_": "CONCEPT_LABEL_COLLISION"})
        self.assertEqual(cands["businessConcepts"]["pedido"]["kind"], "term")
        self.assertEqual(cands["businessConcepts"]["pedido"]["group"], "otro")  # DEF-012: never null
        self.assertEqual(cands["groups"], {"otro": {"label": "Otro"}})
        self.assertEqual(cands["conceptRelationships"], {})  # DEF-012: unresolved endpoints are not candidates

    def test_malformed_graph_fails_closed(self) -> None:
        bad_graphs = [[], "not json", {"rogue": []}, {"terms": {}}, {"terms": [1]},
                      {"terms": [{"domain": "", "name": "x"}]}, {"terms": [{"domain": "d", "name": "x", "synonyms": "s"}]},
                      {"terms": [{"domain": "d", "name": "x", "description": 4}]},
                      {"relationships": [{"source": "a", "target": "b"}]},
                      {"associations": [{"term": "t", "role": "r", "assetRef": "{bad"}]},
                      {"associations": [{"term": "t", "role": "r", "assetRef": [1]}]}]
        for graph in bad_graphs:
            with self.assertRaises(BridgeError, msg=str(graph)):
                reconcile_snowflake_graph_with_sdl(example(), graph, binding_env=ENV)
        with self.assertRaises(BridgeError):
            reconcile_snowflake_graph_with_sdl(example(), {}, binding_env="ghost")


class Req005BridgeCliTests(unittest.TestCase):
    def run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = bridge_main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_cli_egress_reconcile_and_errors(self) -> None:
        code, out, _ = self.run_cli(["egress", "--semantic-view-prefix", "DB.SC"])
        self.assertEqual(code, 0)
        self.assertEqual(out, compile_sdl_to_snowflake_sql(example(), binding_env=ENV,
                                                           semantic_view_fqn_prefix="DB.SC")["sql"])
        with tempfile.TemporaryDirectory() as tmp:
            sql_path = Path(tmp) / "plan.sql"
            code, out, _ = self.run_cli(["egress", "--output", str(sql_path), "--include-drafts"])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["written"], "plan.sql")
            self.assertTrue(sql_path.read_text(encoding="utf-8").startswith("SELECT SYSTEM$"))
            code, _, err = self.run_cli(["egress", "--output", str(Path(tmp) / "plan.txt")])
            self.assertEqual(code, 2)
            self.assertIn(".sql", err)
            graph_path = Path(tmp) / "graph.json"
            graph_path.write_text(json.dumps(sf_graph()), encoding="utf-8")
            code, out, _ = self.run_cli(["reconcile", "--graph", str(graph_path)])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["summary"]["formula_drift"], 1)
            code, _, err = self.run_cli(["reconcile", "--graph", str(Path(tmp) / "missing.json")])
            self.assertEqual(code, 2)
            self.assertNotIn(tmp, err)


# ---------------------------------------------------------------------------
# REQ-006 — inspector / archify / explorer
# ---------------------------------------------------------------------------
class Req006IntegrationTests(unittest.TestCase):
    def test_inspector_summary_and_dry_run(self) -> None:
        code, report = run_validate(EXAMPLE_PATH, SCHEMA_PATH)
        self.assertEqual(code, 0)
        self.assertEqual(report["businessConcepts"]["byKind"],
                         {"dimension": 1, "entity": 2, "metric": 6, "policy": 1, "term": 2})
        self.assertEqual(report["businessConcepts"]["byLifecycleStatus"], {"active": 11, "draft": 1})
        self.assertEqual(report["businessConcepts"]["relationshipCount"], 14)
        self.assertTrue(report["snowflakeEgressDryRun"]["ok"])
        with tempfile.TemporaryDirectory() as tmp:
            code, legacy = run_validate(write_tmp(legacy_v270(), tmp), SCHEMA_PATH)
            self.assertEqual(code, 0)
            self.assertIsNone(legacy["snowflakeEgressDryRun"])
            unsafe = example()
            unsafe["bindings"][ENV]["Order"]["catalog"] = "bad-catalog"
            code, bad = run_validate(write_tmp(unsafe, tmp), SCHEMA_PATH)
            self.assertEqual(code, 1)
            self.assertFalse(bad["snowflakeEgressDryRun"]["ok"])

    def test_inspector_cli_in_process(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = inspector_main(["validate"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["businessConcepts"]["conceptCount"], 12)

    def test_archify_projection_zero_leaks(self) -> None:
        graph = generate_concept_graph_projection()
        text = json.dumps(graph, ensure_ascii=False)
        self.assertEqual(len(graph["concepts"]), 11)
        self.assertIsNone(EMAIL_RE.search(text))
        self.assertNotIn("netRevenue", text)
        self.assertEqual(generate_concept_graph_projection(legacy_v270()), {"concepts": [], "relationships": []})
        leaky = example()
        leaky["businessConcepts"]["order"]["description"] = "Vive en sdl.commerce.orders"
        with self.assertRaises(ArchifyProjectionError):
            generate_concept_graph_projection(leaky)
        drafty = example()
        drafty["businessConcepts"]["order"]["description"] = "Ver Ingresos netos"
        with self.assertRaises(ArchifyProjectionError):
            generate_concept_graph_projection(drafty)
        broken = example()
        broken["businessConcepts"]["order"]["group"] = "ghost"
        with self.assertRaises(ArchifyProjectionError):
            generate_concept_graph_projection(broken)

    def test_explorer_payload_and_html(self) -> None:
        payload = build_explorer_payload()
        self.assertEqual(len(payload["businessConcepts"]), 11)
        self.assertEqual(len(payload["conceptRelationships"]), 13)
        html_doc = generate_explorer_html()
        self.assertIn("Ingresos brutos", html_doc)
        self.assertNotIn("Ingresos netos", html_doc)
        self.assertIsNone(EMAIL_RE.search(html_doc))
        self.assertEqual(build_explorer_payload(legacy_v270())["businessConcepts"], [])


# ---------------------------------------------------------------------------
# REQ-007 / REQ-008 / REQ-009 — example, documents, zero-fingerprint
# ---------------------------------------------------------------------------
class Req007ExampleTests(unittest.TestCase):
    def test_example_coverage_of_kinds_types_and_anchors(self) -> None:
        concepts = EXAMPLE["businessConcepts"]
        rels = EXAMPLE["conceptRelationships"]
        self.assertEqual({c["kind"] for c in concepts.values()}, {"entity", "dimension", "metric", "policy", "term"})
        self.assertEqual({c["group"] for c in concepts.values()}, {"commercial", "fulfillment"})
        self.assertTrue({"derives", "has_part", "has_variant", "applies_to", "measures", "identified_by"}
                        <= {r["type"] for r in rels.values()})
        self.assertIn("draft", {c["lifecycleStatus"] for c in concepts.values()})
        reps = [c.get("representation") for c in concepts.values()]
        self.assertIn({"targetKind": "objectType", "objectType": "Order"}, reps)
        self.assertIn({"targetKind": "property", "objectType": "Order", "property": "orderId"}, reps)
        self.assertIn({"targetKind": "semanticMetric", "semanticView": "dailyOrdersByTenant", "metric": "grossRevenue"}, reps)


DOC_PATH = ROOT / "docs" / "14-business-ontology-e-interoperabilidad.md"
FORBIDDEN_TIME_RE = re.compile(r"\b(semanas?|mes(es)?|trimestres?|weeks?|months?|quarters?)\b", re.IGNORECASE)


def markdown_tables_valid(text: str) -> list[str]:
    problems: list[str] = []
    lines = text.splitlines()
    in_code = False
    i = 0
    while i < len(lines):
        if lines[i].startswith("```"):
            in_code = not in_code
        if not in_code and lines[i].startswith("|") and i + 1 < len(lines) and re.match(r"^\|(\s*:?-{3,}:?\s*\|)+$", lines[i + 1]):
            header_cells = lines[i].count("|") - 1
            if lines[i + 1].count("|") - 1 != header_cells:
                problems.append(f"line {i + 2}: delimiter mismatch")
            j = i + 2
            while j < len(lines) and lines[j].startswith("|"):
                if len(re.findall(r"(?<!\\)\|", lines[j])) - 1 != header_cells:
                    problems.append(f"line {j + 1}: cell count mismatch")
                j += 1
            i = j
            continue
        i += 1
    return problems


class Req008DocumentTests(unittest.TestCase):
    def test_architecture_document_sections(self) -> None:
        text = DOC_PATH.read_text(encoding="utf-8")
        for heading in ("## 1.", "## 2.", "## 3.", "## 4.", "Agentic SPOT", "SYSTEM$CREATE_ONTOLOGY_DOMAIN",
                        "reconcile_snowflake_graph_with_sdl", "SUGGEST", "APPROVE", "(E, R, B, S, G, V, K, C)"):
            self.assertIn(heading, text)
        self.assertEqual(markdown_tables_valid(text), [])
        self.assertIsNone(FORBIDDEN_TIME_RE.search(text))

    def test_cited_internal_files_exist(self) -> None:
        for path in (DOC_PATH, ROOT / "README.md", ROOT / "CHANGELOG.md"):
            text = path.read_text(encoding="utf-8")
            for ref in set(re.findall(r"`((?:docs|poc|schemas|contracts|examples|sql)/[A-Za-z0-9_./-]+)`", text)):
                self.assertTrue((ROOT / ref).exists(), f"{path.name} cites missing {ref}")

    def test_readme_and_changelog(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("**Versión:** 2.8.0", readme)
        self.assertIn("docs/14-business-ontology-e-interoperabilidad.md", readme)
        self.assertEqual(markdown_tables_valid(readme), [])
        self.assertIn("## [v2.8.0]", (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))

    def test_table_checker_detects_errors(self) -> None:
        self.assertTrue(markdown_tables_valid("| a | b |\n|---|---|---|\n"))
        self.assertTrue(markdown_tables_valid("| a | b |\n|---|---|\n| 1 |\n"))
        self.assertEqual(markdown_tables_valid("```\n| a |\n|---|---|\n```\n"), [])


class Req009ZeroRiskTests(unittest.TestCase):
    def test_bridge_has_no_network_or_dynamic_execution(self) -> None:
        import ast
        tree = ast.parse((ROOT / "poc" / "snowflake_ontology_bridge.py").read_text(encoding="utf-8"))
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module.split(".")[0])
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotIn(node.func.id, {"eval", "exec", "compile", "__import__"})
        self.assertFalse(names & {"http", "socket", "socketserver", "urllib", "requests", "subprocess", "snowflake"})



# ---------------------------------------------------------------------------
# REQ-010 — in-process regression of pre-existing paths (only exercised via subprocess elsewhere)
# ---------------------------------------------------------------------------
class Req010InProcessRegressionTests(unittest.TestCase):
    def quiet(self, fn, *args, **kwargs):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = fn(*args, **kwargs)
        return code, out.getvalue()

    def test_inspector_simulate_and_export(self) -> None:
        code, out = self.quiet(inspector_main, ["simulate", "--entity", "Order", "--with-window", "--permissions", "pii:read"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["networkSocketsOpened"], 0)
        code, _ = self.quiet(inspector_main, ["simulate", "--entity", "Ghost"])
        self.assertEqual(code, 1)
        for entity in ("Customer", "Shipment"):
            self.assertEqual(self.quiet(inspector_main, ["simulate", "--entity", entity])[0], 0)
        with tempfile.TemporaryDirectory() as tmp:
            bad = example()
            bad["businessConcepts"]["order"]["group"] = "ghost"
            code, out = self.quiet(inspector_main, ["simulate", "--entity", "Order", "--ontology", str(write_tmp(bad, tmp))])
            self.assertEqual(code, 1)
            self.assertIn("UNKNOWN_CONCEPT_GROUP", json.loads(out)["error"])
            code, out = self.quiet(inspector_main, ["validate", "--ontology", str(write_tmp(bad, tmp))])
            self.assertEqual(code, 1)
            html_path = Path(tmp) / "x" / "explorer.html"
            code, out = self.quiet(inspector_main, ["export-html", "--output", str(html_path), "--locale", "en"])
            self.assertEqual(code, 0)
            self.assertTrue(html_path.is_file())

    def test_archify_and_explorer_cli_in_process(self) -> None:
        from poc.archify_adapter import main as archify_main, _validate_structural_fallback
        from poc.ontology_explorer import main as explorer_main
        code, out = self.quiet(archify_main, ["--diagram", "lifecycle"])
        self.assertEqual((code, json.loads(out)["diagram_type"]), (0, "lifecycle"))
        code, out = self.quiet(archify_main, ["--diagram", "all"])
        self.assertEqual(sorted(json.loads(out)), ["architecture", "erd", "lifecycle"])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.quiet(archify_main, ["--diagram", "all", "--out-dir", tmp])[0], 0)
            self.assertEqual(len(list(Path(tmp).glob("*.json"))), 3)
            self.assertEqual(self.quiet(explorer_main, ["--output", str(Path(tmp) / "e.html")])[0], 0)
        bad_irs = [
            {"diagram_type": "erd", "meta": {}},
            {"diagram_type": "erd", "meta": {"title": "t"}, "schema_version": 2},
            {"diagram_type": "erd", "meta": {"title": "t"}, "schema_version": 1, "entities": []},
            {"diagram_type": "erd", "meta": {"title": "t"}, "schema_version": 1, "entities": [{"id": "1 bad"}]},
            {"diagram_type": "erd", "meta": {"title": "t"}, "schema_version": 1,
             "entities": [{"id": "a", "attributes": [{"name": "x", "key": "fk", "references": "bad"}]}]},
            {"diagram_type": "erd", "meta": {"title": "t"}, "schema_version": 1, "entities": [{"id": "a"}],
             "relationships": [{"from": "a", "to": "zz"}]},
            {"diagram_type": "erd", "meta": {"title": "t"}, "schema_version": 1, "entities": [{"id": "a"}],
             "relationships": [{"from": "a", "to": "a", "identifying": False, "variant": "solid"}]},
            {"diagram_type": "lifecycle", "meta": {"title": "t"}, "schema_version": 2},
            {"diagram_type": "lifecycle", "meta": {"title": "t", "output": "a.html"}, "schema_version": 3,
             "mainPath": ["a"], "states": [{"id": "a"}]},
            {"diagram_type": "lifecycle", "meta": {"title": "t", "output": "a.html"}, "schema_version": 3,
             "mainPath": ["a", "z"], "states": [{"id": "a"}, {"id": "b"}]},
            {"diagram_type": "lifecycle", "meta": {"title": "t", "output": "a.html"}, "schema_version": 3,
             "mainPath": ["a", "b"], "states": [{"id": "a"}, {"id": "b"}], "transitions": []},
            {"diagram_type": "lifecycle", "meta": {"title": "t", "output": "../a.html"}, "schema_version": 3},
            {"diagram_type": "architecture", "meta": {"title": "t"}, "schema_version": 2},
            {"diagram_type": "architecture", "meta": {"title": "t", "output": "a.html"}, "schema_version": 1},
            {"diagram_type": "sequence", "meta": {"title": "t"}},
        ]
        for ir_doc in bad_irs:
            with self.assertRaises(ArchifyProjectionError, msg=str(ir_doc)):
                _validate_structural_fallback(ir_doc)
        _validate_structural_fallback({"diagram_type": "erd", "meta": {"title": "t"}, "schema_version": 1,
                                       "entities": [{"id": "a", "attributes": [{"name": "x", "key": ["pk", "fk"],
                                                                                "references": "a.y"}]}],
                                       "relationships": [{"from": "a", "to": "a", "identifying": False,
                                                          "variant": "dashed"}]})

    def test_engine_filter_operators_and_guards(self) -> None:
        from poc.sdl_engine import ObjectQuery, BatchExportQuery
        engine = seeded_engine()

        def rows(filters: list) -> list:
            return [r["orderId"] for r in engine.fetch(ObjectQuery(object_type="Order", properties=["orderId"],
                                                                   filters=filters), CTX)["rows"]]
        self.assertEqual(rows([{"property": "orderId", "op": "neq", "value": "O1"}]), ["O2"])
        self.assertEqual(rows([{"property": "totalAmount", "op": "gte", "value": 60}]), ["O1"])
        self.assertEqual(rows([{"property": "totalAmount", "op": "lte", "value": 60}]), ["O2"])
        self.assertEqual(rows([{"property": "orderId", "op": "gte", "value": "O2"}]), ["O2"])
        self.assertEqual(rows([{"property": "orderId", "op": "lte", "value": "O1"}]), ["O1"])
        self.assertEqual(rows([{"property": "orderId", "op": "in", "value": ["O2", "O3"]}]), ["O2"])
        self.assertEqual(rows([{"property": "totalAmount", "op": "between", "value": [10, 60]}]), ["O2"])
        self.assertEqual(rows([{"property": "orderId", "op": "between", "value": ["O0", "O1"]}]), ["O1"])
        self.assertEqual(rows([{"property": "customerId", "op": "is_null"}]), ["O1", "O2"])
        self.assertEqual(rows([{"property": "customerId", "op": "is_not_null"}]), [])
        for bad in ([{"property": "orderId", "op": "regex"}], [{"property": "orderId", "op": "in", "value": []}],
                    [{"property": "orderId", "op": "between", "value": [1]}], [{"property": "ghost", "op": "eq"}]):
            with self.assertRaises(OntologyValidationError):
                rows(bad)
        bad_queries = [
            ObjectQuery(object_type="Order", limit=0),
            ObjectQuery(object_type="Ghost"),
            ObjectQuery(object_type="Order", branch="ghost"),
            ObjectQuery(object_type="Order", properties=["ghost"]),
            ObjectQuery(object_type="Order", window={"property": "ghost", "from": "a", "to": "b"}),
            ObjectQuery(object_type="Order", traverse={"link": "ghost", "maxDepth": 1}),
            ObjectQuery(object_type="Shipment", traverse={"link": "shipmentOfOrder", "maxDepth": 2}),
            ObjectQuery(object_type="Order", traverse={"link": "shipmentOfOrder", "maxDepth": 1}),
        ]
        for query in bad_queries:
            with self.assertRaises(OntologyValidationError, msg=str(query)):
                engine.fetch(query, CTX)
        with self.assertRaises(UnauthorizedAccessError):
            engine.fetch(ObjectQuery(object_type="Order"), ExecutionContext("agent", "x", "t", {"deny:all"}))
        with self.assertRaises(OntologyValidationError):
            engine.check_freshness("Ghost", CTX)
        engine.create_wap_branch("b1")
        with self.assertRaises(ValueError):
            engine.create_wap_branch("b1")
        with self.assertRaises(PermissionError):
            engine.write_to_branch("main", "Order", [])
        with self.assertRaises(ValueError):
            engine.write_to_branch("ghost", "Order", [])
        export_bad = [
            BatchExportQuery(object_type="Order", properties=["orderId"], snapshot_id=" "),
            BatchExportQuery(object_type="Order", properties=["orderId"], snapshot_id="snap_001", batch_size_rows=0),
            BatchExportQuery(object_type="Order", properties=["orderId"], snapshot_id="snap_001", max_bytes_scanned=0),
        ]
        for query in export_bad:
            with self.assertRaises(OntologyValidationError):
                engine.export_batch(query, CTX)
        tiny = engine.export_batch(BatchExportQuery(object_type="Order", properties=["orderId", "customerEmail"],
                                                    snapshot_id="snap_001", max_bytes_scanned=5), CTX)
        with self.assertRaises(QuotaExceededError):
            list(tiny["chunks"])

    def test_mcp_protocol_edges_and_stdio(self) -> None:
        server = create_default_server()
        self.assertEqual(json.loads(server.handle_json_line("{bad"))["error"]["code"], -32700)
        self.assertIsNone(server.handle_json_line("   "))
        self.assertIsNone(server.handle_json_line(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})))
        self.assertIsNone(server.handle_json_line(json.dumps({"jsonrpc": "2.0", "method": "ping"})))
        self.assertEqual(server.handle_request([])["error"]["code"], -32600)  # type: ignore[arg-type]
        self.assertEqual(server.handle_request({"jsonrpc": "1.0", "id": 1})["error"]["code"], -32600)
        self.assertEqual(server.handle_request({"jsonrpc": "2.0", "id": 1})["error"]["code"], -32600)
        self.assertEqual(server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "x", "params": [1]})["error"]["code"], -32602)
        self.assertEqual(rpc(server, "nope")["error"]["code"], -32601)
        self.assertEqual(rpc(server, "ping")["result"], {})
        self.assertEqual(rpc(server, "initialize")["result"]["serverInfo"]["version"], "1.3.0")
        self.assertEqual(rpc(server, "resources/read", {"uri": "ontology://ghost"})["error"]["code"], -32602)
        self.assertEqual(rpc(server, "resources/read", {})["error"]["code"], -32602)
        self.assertEqual(rpc(server, "tools/call", {"name": "sdl_sql"})["error"]["code"], -32602)
        self.assertEqual(rpc(server, "tools/call", {"name": "sdl_trace_concept", "arguments": []})["error"]["code"], -32602)
        fresh = rpc(server, "tools/call", {"name": "sdl_check_freshness", "arguments": {"objectType": "Order"}})
        self.assertIn("structuredContent", fresh["result"])
        server.engine.fetch = None  # type: ignore[assignment]  # force an unexpected internal failure
        broken = rpc(server, "tools/call", {"name": "sdl_query_objects", "arguments": {"objectType": "Order", "limit": 1}})
        self.assertEqual(broken["error"], {"code": -32603, "message": "Internal governed server error"})
        stdin = io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"}) + "\n\n")
        stdout = io.StringIO()
        create_default_server().serve_stdio(stdin=stdin, stdout=stdout)
        self.assertEqual(json.loads(stdout.getvalue())["id"], 9)


# ---------------------------------------------------------------------------
# Defense regressions (DEF-012, DEF-015, DEF-021, DEF-023)
FORMAT_VALIDATOR = jsonschema.Draft202012Validator(SCHEMA, format_checker=jsonschema.FormatChecker())


class DefenseRegressionTests(unittest.TestCase):
    def test_def012_draft_candidates_are_schema_valid_when_merged(self) -> None:
        graph = sf_graph()
        graph["terms"].append({"domain": "Dominio Nuevo", "name": "Marca Nueva", "type": "METRIC",
                               "formula": "SUM(x)"})
        graph["relationships"] += [
            {"source": "Núcleo Comercial.Ingresos brutos", "target": "Núcleo Comercial.Pedido", "type": "RELATED_TO"},
            {"source": "Dominio Nuevo.Marca Nueva", "target": "Núcleo Comercial.Pedido", "type": "CUSTOM", "label": "is a"},
            {"source": "Núcleo Comercial.Pedido", "target": "Dominio Nuevo.Marca Nueva", "type": "WEIRD"},
            {"source": "Núcleo Comercial.Pedido", "target": "Núcleo Comercial.Margen bruto", "type": "DERIVES", "label": "l"},
            {"source": "Ghost.Nada", "target": "Núcleo Comercial.Pedido", "type": "DERIVES"},
        ]
        result = reconcile_snowflake_graph_with_sdl(example(), graph, binding_env=ENV)
        cands = result["draftCandidates"]
        merged = example()
        merged["groups"].update(cands["groups"])
        merged["businessConcepts"].update(cands["businessConcepts"])
        merged["conceptRelationships"].update(cands["conceptRelationships"])
        self.assertEqual([e.message for e in FORMAT_VALIDATOR.iter_errors(merged)], [])
        self.assertEqual(validate_ontology_invariants(merged), [])
        for cdef in cands["businessConcepts"].values():
            self.assertTrue(cdef["owner"].endswith("@example.invalid"))
            self.assertIsInstance(cdef["group"], str)
        types = sorted(r["type"] for r in cands["conceptRelationships"].values())
        self.assertEqual(types, ["custom", "derives", "derives", "is_a", "related_to"])
        unresolved = [i for i in result["untracked_in_git"] if i.get("unresolvedEndpoints")]
        self.assertEqual(len(unresolved), 1)  # 'Ghost.Nada' exists neither in Git nor as candidate

    def test_def015_owner_email_format_is_enforced(self) -> None:
        doc = example()
        cid = next(iter(doc["businessConcepts"]))
        doc["businessConcepts"][cid]["owner"] = "not-an-email"
        with tempfile.TemporaryDirectory() as tmp:
            path = write_tmp(doc, tmp)
            with self.assertRaises(jsonschema.ValidationError):
                SDLEngine(path, SCHEMA_PATH)
            code, report = run_validate(path, SCHEMA_PATH)
        self.assertNotEqual(code, 0)
        self.assertFalse(report["valid"])
        self.assertTrue(any("email" in e["message"] for e in report["schemaErrors"]))

    def test_def021_embedded_emails_never_leave_mcp(self) -> None:
        doc = example()
        cid = next(c for c, d in doc["businessConcepts"].items() if d["lifecycleStatus"] == "active")
        concept = doc["businessConcepts"][cid]
        concept["description"] = "Contacto: boss@corp.example"
        concept["synonyms"] = concept.get("synonyms", []) + ["alias mail ops@corp.example"]
        rid = next(r for r, d in doc["conceptRelationships"].items() if d["lifecycleStatus"] == "active")
        doc["conceptRelationships"][rid]["rationale"] = "ver rel@corp.example"
        server = SDLMCPServer(seeded_engine(doc))
        text = rpc(server, "resources/read", {"uri": "ontology://concepts"}, ctx=CTX)["result"]["contents"][0]["text"]
        self.assertNotIn("@", text)
        self.assertIn("Contacto: boss", text)
        traced = trace_call(server, {"concept": cid, "direction": "definition"}, ctx=CTX)
        self.assertNotIn("@", json.dumps(traced["result"]))

    def test_def023_non_string_group_is_controlled_error(self) -> None:
        engine = seeded_engine()
        for bad in (["commercial"], {"g": 1}, 5):
            with self.assertRaises(OntologyValidationError):
                engine.resolve_concept("Pedido", group=bad)  # type: ignore[arg-type]


    def test_archify_slug_and_real_schema_validation_paths(self) -> None:
        from poc.archify_adapter import _extract_domain_slug, generate_erd_ir, validate_archify_ir
        binds = {"prod": {"Order": {"namespace": "Sales_NS"}, "Other": {"namespace": " "}}, "bad": "x"}
        self.assertEqual(_extract_domain_slug("Order", {}, binds, redact_physical_bindings=False), "sales_ns")
        self.assertEqual(_extract_domain_slug("Other", {"owner": ""}, binds, redact_physical_bindings=False), "core")
        self.assertEqual(_extract_domain_slug("X", {"owner": "domain-ops@x.example"}, {}), "ops")
        self.assertEqual(_extract_domain_slug("X", {"owner": "9a@x.example"}, {}), "n_9a")
        ir = generate_erd_ir(example())
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            with self.assertRaises(FileNotFoundError):
                validate_archify_ir(ir, schemas_dir=d / "ghost", require_real_schemas=True)
            (d / "common.schema.json").write_text(json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema",
                                                                  "$id": "common.schema.json", "type": "object"}))
            (d / "lifecycle.schema.json").write_text(json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema"}))
            (d / "erd.schema.json").write_text(json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema",
                                                               "required": ["diagram_type"]}))
            self.assertTrue(validate_archify_ir(ir, schemas_dir=d))
            (d / "erd.schema.json").write_text(json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema",
                                                               "required": ["nope"]}))
            with self.assertRaises(jsonschema.ValidationError):
                validate_archify_ir(ir, schemas_dir=d)


class DefenseRound2RegressionTests(unittest.TestCase):
    """Ronda 2 de defensa: DEF-R2-013..DEF-R2-019."""

    def _concepts_text(self, doc: dict) -> str:
        server = SDLMCPServer(seeded_engine(doc))
        return rpc(server, "resources/read", {"uri": "ontology://concepts"}, ctx=CTX)["result"]["contents"][0]["text"]

    def test_def_r2_013_rfc_email_forms_never_keep_at(self) -> None:
        for raw in ("x@[10.0.0.1]", '"john doe"@corp.example', "a@@b.co", "@@lead", "tail@"):
            doc = example()
            doc["businessConcepts"]["order"]["description"] = f"Contacto {raw} fin"
            server = SDLMCPServer(seeded_engine(doc))
            text = rpc(server, "resources/read", {"uri": "ontology://concepts"}, ctx=CTX)["result"]["contents"][0]["text"]
            self.assertNotIn("@", text, raw)
            traced = trace_call(server, {"concept": "order", "direction": "definition"}, ctx=CTX)
            self.assertNotIn("@", json.dumps(traced["result"], ensure_ascii=False), raw)
            self.assertIn("Contacto", traced["result"]["structuredContent"]["concept"]["description"])

    def test_def_r2_014_v280_items_declared_in_top_level_lists(self) -> None:
        spec = json.loads((ROOT / "schemas" / "mcp-tools.json").read_text(encoding="utf-8"))
        self.assertNotIn("v280Extensions", spec)
        self.assertEqual([t["name"] for t in spec["tools"]],
                         ["sdl_query_objects", "sdl_check_freshness", "sdl_trace_concept"])
        self.assertEqual([r["uri"] for r in spec["resources"]],
                         ["ontology://catalog", "ontology://standards", "ontology://concepts"])
        server = SDLMCPServer(seeded_engine())
        # First page stays literal for test_sdl_poc.py test_5 (line 197) / test_6 (line 219).
        first = rpc(server, "tools/list")["result"]
        self.assertEqual([t["name"] for t in first["tools"]], ["sdl_query_objects", "sdl_check_freshness"])
        second = rpc(server, "tools/list", {"cursor": first["nextCursor"]})["result"]
        self.assertEqual([t["name"] for t in second["tools"]], ["sdl_trace_concept"])
        self.assertNotIn("nextCursor", second)

    def test_def_r2_014_pagination_fallback_without_metadata(self) -> None:
        spec = json.loads((ROOT / "schemas" / "mcp-tools.json").read_text(encoding="utf-8"))
        spec.pop("listPagination")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mcp.json"
            path.write_text(json.dumps(spec), encoding="utf-8")
            server = SDLMCPServer(seeded_engine(), mcp_spec_path=path)
        listed = rpc(server, "tools/list")["result"]
        self.assertEqual(len(listed["tools"]), 3)
        self.assertNotIn("nextCursor", listed)

    def test_def_r2_015_explorer_blocks_uppercase_physical_synonym(self) -> None:
        for token in ("GROSS_TOTAL", "Cust_Email"):
            doc = example()
            doc["businessConcepts"]["grossRevenue"]["synonyms"] = ["Ventas brutas", "Gross Sales", token]
            with self.assertRaises(ArchifyProjectionError):
                generate_explorer_html(doc)
            with self.assertRaises(ArchifyProjectionError):
                generate_concept_graph_projection(doc)
        # Logical names that merely case-match physical tables stay valid (test_sdl_v270.py test_07).
        self.assertIn("Ingresos brutos", generate_explorer_html(example()))

    def test_def_r2_016_concepts_resource_fails_closed_on_physical_token(self) -> None:
        for token in ("gross_total", "GROSS_TOTAL"):
            doc = example()
            doc["businessConcepts"]["grossRevenue"]["synonyms"] = ["Ventas brutas", token]
            server = SDLMCPServer(seeded_engine(doc))
            res = rpc(server, "resources/read", {"uri": "ontology://concepts"}, ctx=CTX)
            self.assertNotIn("result", res)
            self.assertEqual(res["error"]["code"], -32603)
            self.assertNotIn("gross_total", json.dumps(res).casefold())
        self.assertNotIn("gross_total", self._concepts_text(example()).casefold())

    def test_def_r2_017_reversed_symmetric_edge_is_in_sync(self) -> None:
        doc = example()
        doc["conceptRelationships"]["symRel"] = {"source": "order", "target": "shipment", "type": "related_to",
                                                 "lifecycleStatus": "active"}
        self.assertEqual(codes(doc), set())
        for sf_type in ("RELATED_TO", "EQUIVALENT_TO"):
            if sf_type == "EQUIVALENT_TO":
                doc["conceptRelationships"]["symRel"]["type"] = "equivalent_to"
            graph = {"domains": [], "terms": [], "associations": [], "relationships": [
                {"source": "Ejecución Logística.Envío", "target": "Núcleo Comercial.Pedido", "type": sf_type}]}
            report = reconcile_snowflake_graph_with_sdl(doc, graph, binding_env=ENV)
            self.assertEqual(report["untracked_in_git"], [], sf_type)
            self.assertIn({"entity": "relationship", "relationship": "symRel"}, report["in_sync"])
        # Asymmetric edges stay direction-sensitive.
        graph = {"domains": [], "terms": [], "associations": [], "relationships": [
            {"source": "Ejecución Logística.Envío", "target": "Núcleo Comercial.Pedido", "type": "HAS_PART"}]}
        report = reconcile_snowflake_graph_with_sdl(example(), graph, binding_env=ENV)
        self.assertEqual(len(report["untracked_in_git"]), 1)

    def test_def_r2_017_untracked_symmetric_pair_yields_one_valid_candidate(self) -> None:
        graph = {"domains": [], "terms": [], "associations": [], "relationships": [
            {"source": "Ejecución Logística.Envío", "target": "Núcleo Comercial.Ticket medio", "type": "RELATED_TO"},
            {"source": "Núcleo Comercial.Ticket medio", "target": "Ejecución Logística.Envío", "type": "RELATED_TO"}]}
        report = reconcile_snowflake_graph_with_sdl(example(), graph, binding_env=ENV)
        rels = report["draftCandidates"]["conceptRelationships"]
        self.assertEqual(len(rels), 1)
        self.assertEqual(sum(1 for u in report["untracked_in_git"] if u.get("duplicateOfCandidate")), 1)
        merged = example()
        merged["conceptRelationships"].update(rels)
        self.assertNotIn("DUPLICATE_RELATIONSHIP", codes(merged))

    def test_def_r2_018_non_finite_metric_values_rejected(self) -> None:
        for raw in ("NaN", "inf", "-Infinity"):
            with tempfile.TemporaryDirectory() as tmp:
                engine = SDLEngine(write_tmp(example(), tmp), SCHEMA_PATH)
            engine.seed_initial_snapshot(
                orders=[{"order_id": "O1", "tenant_id": "tenant-a", "gross_total": raw,
                         "updated_at": "2026-12-01T00:00:00Z"}], shipments=[])
            with self.assertRaises(OntologyValidationError):
                engine.trace_concept_lineage("grossRevenue", "impact", ctx=CTX)
            res = trace_call(SDLMCPServer(engine), {"concept": "grossRevenue", "direction": "impact"}, ctx=CTX)
            self.assertEqual(res["error"]["code"], -32602, raw)
            json.loads(json.dumps(res, allow_nan=False), parse_constant=self.fail)
            self.assertNotIn("result", res)

    def test_def_r2_018_sum_overflow_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine = SDLEngine(write_tmp(example(), tmp), SCHEMA_PATH)
        engine.seed_initial_snapshot(orders=[
            {"order_id": f"O{i}", "tenant_id": "tenant-a", "gross_total": "1e308", "updated_at": "2026-12-01T00:00:00Z"}
            for i in range(2)], shipments=[])
        with self.assertRaisesRegex(OntologyValidationError, "non-finite"):
            engine.trace_concept_lineage("grossRevenue", "impact", ctx=CTX)

    def test_def_r2_019_catalog_redacts_owner_emails(self) -> None:
        server = SDLMCPServer(seeded_engine())
        text = rpc(server, "resources/read", {"uri": "ontology://catalog"}, ctx=CTX)["result"]["contents"][0]["text"]
        self.assertNotIn("@", text)
        self.assertIsNone(EMAIL_RE.search(text))
        catalog = json.loads(text)
        owners = {o["owner"] for o in catalog["objectTypes"].values() if "owner" in o}
        self.assertIn("domain-commerce", owners)
        self.assertNotIn("bindings", catalog)


# ---------------------------------------------------------------------------
# GAL-001..GAL-010 — endurecimientos de la auditoría Galactus (API_CONTRACT real de Snowflake)
# ---------------------------------------------------------------------------
def _official_graph() -> dict:
    """Sobre oficial de SYSTEM$GET_ONTOLOGY_GRAPH() (API_CONTRACT_READ) sobre el ejemplo."""
    return {
        "domains": [{"domainId": "41001", "name": "Núcleo Comercial"}, {"domainId": "41002", "name": "Ejecución Logística"}],
        "terms": [
            {"termId": "1", "name": "Pedido", "itemKind": "ENTITY", "domainId": "41001", "domain": "Núcleo Comercial",
             "subtitle": "Compromiso comercial de compra emitido por un cliente."},
            {"termId": "2", "name": "Ingresos brutos", "itemKind": "METRIC", "domainId": "41001",
             "subtitle": "Suma del importe bruto de los pedidos."},
            {"termId": "3", "name": "Ticket medio", "itemKind": "METRIC", "domainId": "41001", "domain": "Núcleo Comercial",
             "subtitle": "Ingresos brutos divididos por el número de pedidos."},
            {"termId": "4", "name": "KPI Nuevo Horizon", "itemKind": "METRIC", "domainId": "41001",
             "domain": "Núcleo Comercial", "subtitle": ""},
        ],
        "relationships": [{"sourceTermId": "2", "targetTermId": "3", "relationshipType": "DERIVES", "label": None,
                           "sourceType": "MANUAL"}],
        "associations": [
            {"associationId": "a-1", "termId": "1", "objectName": "ORDERS", "objectType": "Table",
             "fqn": "SDL.COMMERCE.ORDERS", "dimensionName": None, "subObjectType": None, "subObjectName": None,
             "associationRole": "DESCRIBES", "validity": "VALID"},
            {"associationId": "a-2", "termId": "1", "objectName": "ORDERS", "objectType": "Table",
             "fqn": "SDL.COMMERCE.ORDERS", "associationRole": "DESCRIBES", "validity": "STALE"},
        ],
        "counts": {"domains": 2, "terms": 4, "relationships": 1, "associations": 2},
        "error": False,
    }


def _engine_for(doc: dict) -> SDLEngine:
    with tempfile.TemporaryDirectory() as tmp:
        return SDLEngine(write_tmp(doc, tmp), SCHEMA_PATH)


class GalactusHardeningTests(unittest.TestCase):
    def test_gal_001_draft_term_uses_official_domain_and_item_kind_keys(self) -> None:
        allowed = {"name", "domainId", "domainName", "itemKind", "scope", "description", "tags", "synonyms",
                   "formula", "exclusions", "formulaSource", "sourceType"}
        out = compile_sdl_to_snowflake_sql(example(), binding_env=ENV, semantic_view_fqn_prefix="ANALYTICS.SEMANTIC")
        payloads = {p["ref"]: json.loads(split_sql_args(p["sql"])[0]) for p in out["plan"] if p["kind"] == "term"}
        self.assertEqual(len(payloads), 11)
        for cid, payload in payloads.items():
            self.assertLessEqual(set(payload), allowed, cid)
            self.assertNotIn("domain", payload)
            self.assertNotIn("type", payload)
            self.assertIn(payload["itemKind"], {"TERM", "METRIC", "ENTITY", "DIMENSION", "POLICY"})
            if payload["itemKind"] != "METRIC":
                self.assertFalse({"formula", "exclusions", "formulaSource"} & set(payload), cid)
        self.assertEqual(payloads["grossRevenue"]["domainName"], "Núcleo Comercial")
        self.assertEqual(payloads["grossRevenue"]["itemKind"], "METRIC")
        with_ids = compile_sdl_to_snowflake_sql(example(), binding_env=ENV, domain_ids={"commercial": "41001"})
        ids = {p["ref"]: json.loads(split_sql_args(p["sql"])[0]) for p in with_ids["plan"] if p["kind"] == "term"}
        self.assertEqual(ids["grossRevenue"]["domainId"], "41001")
        self.assertNotIn("domainName", ids["grossRevenue"])
        self.assertEqual(ids["shipment"]["domainName"], "Ejecución Logística")  # unmapped group keeps domainName
        for bad in ({"ghost": "1"}, {"commercial": ""}, ["41001"]):
            with self.assertRaises(BridgeError):
                compile_sdl_to_snowflake_sql(example(), binding_env=ENV, domain_ids=bad)  # type: ignore[arg-type]

    def test_gal_002_official_get_ontology_graph_envelope(self) -> None:
        report = reconcile_snowflake_graph_with_sdl(example(), _official_graph(), binding_env=ENV)
        in_sync = {(i["entity"], i.get("concept") or i.get("relationship")) for i in report["in_sync"]}
        self.assertEqual(in_sync, {("term", "order"), ("term", "grossRevenue"), ("term", "averageOrderValue"),
                                   ("relationship", "grossRevenueDerivesAov"), ("association", "order")})
        self.assertEqual(report["definition_drift"], [])  # synonyms absent in the official export: never drift
        self.assertEqual([o["validity"] for o in report["orphan_representation"]], ["STALE"])
        cand = report["draftCandidates"]["businessConcepts"]["kpiNuevoHorizon"]
        self.assertEqual(cand["kind"], "metric")  # itemKind honoured, never downgraded to 'term'
        self.assertTrue(cand["description"].strip())  # empty subtitle never produces an invalid candidate
        with self.assertRaisesRegex(BridgeError, "Insufficient privileges"):
            reconcile_snowflake_graph_with_sdl(example(), {"error": True, "errorMessage": "Insufficient privileges"},
                                               binding_env=ENV)
        for bad in ({"error": "yes"}, {"counts": []}, {"terms": [], "relationships": [{"sourceTermId": "9", "targetTermId": "1",
                                                                                      "relationshipType": "DERIVES"}]}):
            with self.assertRaises(BridgeError):
                reconcile_snowflake_graph_with_sdl(example(), bad, binding_env=ENV)
        # Simplified synthetic shape keeps working; a cleared description is explicit drift, not a crash.
        empty = reconcile_snowflake_graph_with_sdl(
            example(), {"terms": [{"domain": "Núcleo Comercial", "name": "Pedido", "description": ""}]}, binding_env=ENV)
        self.assertEqual([d["field"] for d in empty["definition_drift"]], ["description"])

    def test_gal_003_truncation_semantic_view_map_and_warnings(self) -> None:
        doc = example()
        long_desc = "Regla gobernada de ingresos consolidados: " + "x" * 260
        doc["businessConcepts"]["grossRevenue"]["description"] = long_desc
        out = compile_sdl_to_snowflake_sql(doc, binding_env=ENV, semantic_view_fqn_prefix="ANALYTICS.SEMANTIC",
                                           semantic_view_map={"dailyOrdersByTenant": "SV_DAILY_ORDERS_BY_TENANT"})
        self.assertEqual(out["warnings"], [{"concept": "grossRevenue", "code": "DESCRIPTION_TRUNCATED_BY_SNOWFLAKE",
                                            "length": len(long_desc), "limit": 270}])
        sv = [json.loads(split_sql_args(p["sql"])[1]) for p in out["plan"]
              if p["kind"] == "association" and p["ref"] == "grossRevenue"][0]
        self.assertEqual(sv["fqn"], "ANALYTICS.SEMANTIC.SV_DAILY_ORDERS_BY_TENANT")
        full = compile_sdl_to_snowflake_sql(doc, binding_env=ENV, semantic_view_map={"dailyOrdersByTenant": "DB.SCH.SV_X"})
        self.assertIn("DB.SCH.SV_X", full["sql"])  # fully qualified map needs no prefix
        graph = {"terms": [{"domain": "Núcleo Comercial", "name": "Ingresos brutos", "itemKind": "METRIC",
                            "description": long_desc[:270], "synonyms": ["Ventas brutas", "Gross Sales"],
                            "formula": "SUM(totalAmount)"}],
                 "associations": [{"term": "Núcleo Comercial.Ingresos brutos", "role": "RELATED_SEMANTIC_VIEW",
                                   "assetRef": sv}]}
        recon = reconcile_snowflake_graph_with_sdl(doc, graph, binding_env=ENV,
                                                   semantic_view_map={"dailyOrdersByTenant": "SV_DAILY_ORDERS_BY_TENANT"})
        self.assertEqual(recon["definition_drift"], [])
        self.assertEqual(sorted(i["entity"] for i in recon["in_sync"]), ["association", "term"])
        graph["terms"][0]["description"] = long_desc[:269] + "y"
        self.assertEqual(len(reconcile_snowflake_graph_with_sdl(doc, graph, binding_env=ENV)["definition_drift"]), 1)
        for bad in ({"ghostView": "X"}, {"dailyOrdersByTenant": "A.B"}, {"dailyOrdersByTenant": "bad name"}, "x"):
            with self.assertRaises(BridgeError):
                compile_sdl_to_snowflake_sql(doc, binding_env=ENV, semantic_view_map=bad)  # type: ignore[arg-type]

    def test_gal_004_canonical_formula_respects_word_boundaries_and_literals(self) -> None:
        from poc.sdl_engine import canonical_formula
        self.assertNotEqual(canonical_formula("COUNT(DISTINCT orderId)"), canonical_formula("COUNT(distinctOrderId)"))
        self.assertNotEqual(canonical_formula("SUM(CASE WHEN s = 'PAID IN FULL' THEN a ELSE 0 END)"),
                            canonical_formula("SUM(CASE WHEN s = 'paidinfull' THEN a ELSE 0 END)"))
        self.assertNotEqual(canonical_formula("x = 'PAID'"), canonical_formula("x = 'paid'"))
        self.assertEqual(canonical_formula(" sum( totalAmount ) "), canonical_formula("SUM(totalAmount)"))
        self.assertEqual(canonical_formula("count ( distinct   orderId )"), "count(distinct orderid)")
        self.assertEqual(canonical_formula("a = 'it''s  X'"), "a='it''s  X'")
        self.assertEqual(canonical_formula("a = 'open"), "a='open")  # unterminated literal kept verbatim
        doc = example()
        doc["objectTypes"]["Order"]["properties"]["distinctOrderId"] = {"type": "string", "sensitivity": "internal"}
        doc["bindings"][ENV]["Order"]["unbound"].append("distinctOrderId")
        doc["semanticViews"]["dailyOrdersByTenant"]["metrics"]["orderCount"]["expression"] = "COUNT(distinctOrderId)"
        doc["businessConcepts"]["orderCount"]["formula"] = "COUNT(DISTINCT orderId)"
        self.assertIn("FORMULA_DRIFT", codes(doc))
        recon = reconcile_snowflake_graph_with_sdl(example(), {"terms": [
            {"domain": "Núcleo Comercial", "name": "Ingresos brutos", "itemKind": "METRIC",
             "formula": "SUM(CASE WHEN status = 'paidinfull' THEN totalAmount ELSE 0 END)"}]}, binding_env=ENV)
        self.assertEqual(len(recon["formula_drift"]), 1)

    def test_gal_005_only_active_items_expected_and_candidates_merge_cleanly(self) -> None:
        doc = example()
        doc["businessConcepts"]["retiredKpi"] = {
            "kind": "metric", "label": "KPI Retirado", "description": "Obsoleto.", "owner": "domain-commerce@enterprise.org",
            "group": "commercial", "lifecycleStatus": "deprecated", "formula": "SUM(totalAmount)"}
        leaked = {
            "terms": [{"domain": "Núcleo Comercial", "name": "Ingresos netos", "itemKind": "METRIC",
                       "description": "Ingresos brutos menos devoluciones (en diseño).", "synonyms": [],
                       "formula": "grossRevenue - refunds"},
                      {"domain": "Núcleo Comercial", "name": "KPI Retirado", "itemKind": "METRIC",
                       "description": "Obsoleto.", "synonyms": [], "formula": "SUM(totalAmount)"}],
            "relationships": [{"source": "Núcleo Comercial.Ingresos brutos", "target": "Núcleo Comercial.Ingresos netos",
                               "type": "DERIVES"}]}
        recon = reconcile_snowflake_graph_with_sdl(doc, leaked, binding_env=ENV)
        self.assertEqual(recon["in_sync"], [])
        drift = sorted((d.get("concept") or d.get("relationship"), d["gitLifecycleStatus"])
                       for d in recon["definition_drift"] if d["field"] == "lifecycleStatus")
        self.assertEqual(drift, [("grossRevenueDerivesNet", "draft"), ("netRevenue", "draft"), ("retiredKpi", "deprecated")])
        poison = {
            "terms": [{"domain": "Núcleo Comercial", "name": "Concepto Con Sinonimo Colisionante", "itemKind": "TERM",
                       "description": "Colisiona con AOV y trae sinónimo vacío.", "synonyms": ["AOV", "", "Válido"]}],
            "relationships": [{"source": "Núcleo Comercial.Pedido", "target": "Ejecución Logística.Envío", "type": "MEASURES"},
                              {"source": "Núcleo Comercial.Ticket medio", "target": "Núcleo Comercial.Ingresos brutos",
                               "type": "DERIVES"}]}
        cands = reconcile_snowflake_graph_with_sdl(example(), poison, binding_env=ENV)["draftCandidates"]
        self.assertEqual(cands["businessConcepts"]["conceptoConSinonimoColisionante"]["synonyms"], ["Válido"])
        self.assertEqual(cands["conceptRelationships"], {})
        self.assertEqual(sorted(cands["rejected"].values()), ["CONCEPT_CYCLE", "RELATIONSHIP_ROLE_MISMATCH"])
        merged = example()
        merged["groups"].update(cands["groups"])
        merged["businessConcepts"].update(cands["businessConcepts"])
        merged["conceptRelationships"].update(cands["conceptRelationships"])
        strict = jsonschema.Draft202012Validator(SCHEMA, format_checker=jsonschema.FormatChecker())
        self.assertEqual(list(strict.iter_errors(merged)), [])
        self.assertEqual(codes(merged), set())
        wrong_subtype = {"associations": [{"term": "Núcleo Comercial.Ingresos brutos", "role": "RELATED_SEMANTIC_VIEW",
                                           "assetRef": {"refType": "SEMANTIC_VIEW", "fqn": "A.B.DAILYORDERSBYTENANT",
                                                        "subObjectType": "DIMENSION", "subObjectName": "GROSSREVENUE"}}]}
        sub = reconcile_snowflake_graph_with_sdl(example(), wrong_subtype, binding_env=ENV)
        self.assertEqual((sub["in_sync"], len(sub["orphan_representation"])), ([], 1))
        wrong_subtype["associations"][0]["assetRef"]["subObjectType"] = "METRIC"
        self.assertEqual(len(reconcile_snowflake_graph_with_sdl(example(), wrong_subtype, binding_env=ENV)["in_sync"]), 1)

    def test_gal_006_trace_concept_and_descriptions_fail_closed_on_physical_tokens(self) -> None:
        doc = example()
        doc["businessConcepts"]["grossRevenue"]["synonyms"] = ["Ventas brutas", "gross_total"]
        with _engine_for(doc) as engine:
            engine.seed_initial_snapshot(orders=[], shipments=[])
            server = SDLMCPServer(engine, default_context=CTX)
            for direction in ("definition", "impact", "root_cause"):
                resp = trace_call(server, {"concept": "grossRevenue", "direction": direction})
                self.assertEqual(resp["error"]["code"], -32603, direction)
                self.assertNotIn("gross_total", json.dumps(resp))
        upper = example()
        upper["businessConcepts"]["order"]["description"] = "Reside físicamente en SDL.COMMERCE.ORDERS."
        rel = example()
        rel["conceptRelationships"]["grossRevenueDerivesAov"]["rationale"] = "Calculado desde GROSS_TOTAL."
        for bad in (upper, rel):
            with self.assertRaises(ArchifyProjectionError):
                generate_explorer_html(bad)
            with self.assertRaises(ArchifyProjectionError):
                generate_concept_graph_projection(bad)
            with _engine_for(bad) as engine:
                resp = rpc(SDLMCPServer(engine, default_context=CTX), "resources/read", {"uri": "ontology://concepts"})
                self.assertEqual(resp["error"]["code"], -32603)
                self.assertNotIn("COMMERCE", json.dumps(resp))
        with _engine_for(example()) as engine:  # clean ontology still traces
            engine.seed_initial_snapshot(orders=[], shipments=[])
            ok = trace_call(SDLMCPServer(engine, default_context=CTX), {"concept": "grossRevenue", "direction": "definition"})
            self.assertFalse(ok["result"]["isError"])

    def test_gal_007_unicode_normalization(self) -> None:
        import unicodedata
        from poc.sdl_engine import normalize_term
        nfc, nfd = unicodedata.normalize("NFC", "Envío"), unicodedata.normalize("NFD", "Envío")
        self.assertNotEqual(nfc, nfd)
        self.assertEqual(normalize_term(nfd), normalize_term(nfc))
        self.assertEqual(normalize_term("  Ventas \t  Brutas "), "ventas brutas")
        self.assertEqual(normalize_term("\ufb01lial"), "filial")  # NFKC ligature
        doc = example()
        doc["businessConcepts"]["shipmentDup"] = {"kind": "entity", "label": nfd, "description": "Duplicado NFD.",
                                                  "owner": "domain-logistics@enterprise.org", "group": "fulfillment",
                                                  "lifecycleStatus": "active"}
        self.assertIn("CONCEPT_LABEL_COLLISION", codes(doc))
        with _engine_for(example()) as engine:
            self.assertEqual(engine.resolve_concept(nfd, ctx=CTX)["id"], "shipment")
        recon = reconcile_snowflake_graph_with_sdl(example(), {"terms": [
            {"domain": unicodedata.normalize("NFD", "Núcleo Comercial"), "name": "Pedido", "itemKind": "ENTITY",
             "description": "Compromiso comercial de compra emitido por un cliente.", "synonyms": ["Orden de compra"]}]},
            binding_env=ENV)
        self.assertEqual((recon["untracked_in_git"], recon["draftCandidates"]["groups"]), ([], {}))
        self.assertEqual(len(recon["in_sync"]), 1)

    def test_gal_008_count_star_numeric_distinct_and_empty_sum(self) -> None:
        star = example()
        star["semanticViews"]["dailyOrdersByTenant"]["metrics"]["orderCount"]["expression"] = "COUNT(*)"
        star["businessConcepts"]["orderCount"]["formula"] = "COUNT(*)"
        rows = [{"order_id": f"O{i}", "tenant_id": t, "gross_total": "1", "updated_at": "2026-12-01T00:00:00Z"}
                for i, t in enumerate(("tenant-a", "tenant-a", "tenant-b"))]
        with _engine_for(star) as engine:
            engine.seed_initial_snapshot(orders=rows, shipments=[])
            res = engine.trace_concept_lineage("orderCount", "impact", ctx=CTX)["metrics"]["orderCount"]
            self.assertEqual((res["evaluated"], res["value"]), (True, 2))  # RLS: only tenant-a rows
        bad_star = example()
        bad_star["semanticViews"]["dailyOrdersByTenant"]["metrics"]["grossRevenue"]["expression"] = "SUM(*)"
        bad_star["businessConcepts"]["grossRevenue"].pop("formula", None)
        with _engine_for(bad_star) as engine:
            engine.seed_initial_snapshot(orders=rows, shipments=[])
            res = engine.trace_concept_lineage("grossRevenue", "impact", ctx=CTX)["metrics"]["grossRevenue"]
            self.assertEqual(res["reason"], "UNSUPPORTED_EXPRESSION")
        distinct = example()
        distinct["semanticViews"]["dailyOrdersByTenant"]["metrics"]["grossRevenue"]["fn"] = "count_distinct"
        with _engine_for(distinct) as engine:
            engine.seed_initial_snapshot(orders=[
                {"order_id": f"O{i}", "tenant_id": "tenant-a", "gross_total": v, "updated_at": "2026-12-01T00:00:00Z"}
                for i, v in enumerate((100, 100.0, "100.00", "7"))], shipments=[])
            value = engine.trace_concept_lineage("grossRevenue", "impact", ctx=CTX)["metrics"]["grossRevenue"]["value"]
            self.assertEqual(value, 2)
        with _engine_for(example()) as engine:
            engine.seed_initial_snapshot(orders=[], shipments=[])
            self.assertIsNone(engine.trace_concept_lineage("grossRevenue", "impact", ctx=CTX)["metrics"]["grossRevenue"]["value"])

    def test_gal_009_explorer_renders_concepts_safely(self) -> None:
        doc = example()
        payload = "</script><script>window.__pwned=1</script><svg onload=alert(1)>\u2028\u2029"
        doc["businessConcepts"]["grossRevenue"]["synonyms"] = ["Ventas brutas", payload]
        doc["conceptRelationships"]["grossRevenueDerivesAov"]["rationale"] = payload
        html_doc = generate_explorer_html(doc)
        js = html_doc[html_doc.index("<script>\n(function ()"):]
        self.assertIn("DATA.businessConcepts", js)
        self.assertIn("DATA.conceptRelationships", js)
        self.assertIn('id="concepts-panel"', html_doc)
        self.assertNotIn("innerHTML", html_doc)
        self.assertNotIn(". badge-warn", html_doc)
        self.assertIn(".badge-warn {", html_doc)
        self.assertNotIn("\u2028", html_doc)
        self.assertNotIn("\u2029", html_doc)
        self.assertIn("\\u2028", html_doc)
        self.assertNotIn("</script><script>", html_doc)

    def test_gal_010_engine_lifecycle_and_format_checker(self) -> None:
        import gc
        import warnings
        from poc.inspector import run_simulate
        engine = _engine_for(example())
        conn = engine.conn
        engine.close()
        engine.close()  # idempotent
        self.assertIsNone(engine.conn)
        with self.assertRaises(Exception):
            conn.execute("SELECT 1")
        with _engine_for(example()) as ctx_engine:
            inner = ctx_engine.conn
        self.assertIsNone(ctx_engine.conn)
        with self.assertRaises(Exception):
            inner.execute("SELECT 1")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            code, out = run_simulate(EXAMPLE_PATH, SCHEMA_PATH, entity="NonExistentEntity", actor_id="probe",
                                     tenant_id="tenant-sim", permissions=set(), with_window=False)
            gc.collect()
        self.assertEqual(code, 1)
        self.assertIn("Unknown objectType", out["error"])
        self.assertEqual([w for w in caught if issubclass(w.category, ResourceWarning)], [])
        bad_owner = example()
        bad_owner["businessConcepts"]["order"]["owner"] = "not-an-email"
        with self.assertRaisesRegex(BridgeError, "schema violation"):
            compile_sdl_to_snowflake_sql(bad_owner, binding_env=ENV)
        with self.assertRaises(jsonschema.ValidationError):
            generate_explorer_html(bad_owner)
        with _engine_for(example()) as engine:
            engine.seed_initial_snapshot(orders=[], shipments=[])
            server = SDLMCPServer(engine, default_context=CTX)
            bad = trace_call(server, {"concept": "grossRevenue", "direction": "impact",
                                      "window": {"property": "updatedAt", "from": "NOT-A-DATE-TIME", "to": "ALSO-INVALID"}})
            self.assertEqual(bad["error"]["code"], -32602)
            impossible = trace_call(server, {"concept": "grossRevenue", "direction": "impact",
                                             "window": {"property": "updatedAt", "from": "2026-13-01T00:00:00Z",
                                                        "to": "2026-12-31T23:59:59Z"}})
            self.assertEqual(impossible["error"]["code"], -32602)
            good = trace_call(server, {"concept": "grossRevenue", "direction": "impact",
                                       "window": {"property": "updatedAt", "from": "2026-12-01T00:00:00Z",
                                                  "to": "2026-12-31T23:59:59+00:00"}})
            self.assertIn("result", good)
            self.assertEqual(trace_call(server, {"concept": "grossRevenue", "direction": "impact", "maxHops": True})
                             ["error"]["code"], -32602)


if __name__ == "__main__":
    unittest.main()
