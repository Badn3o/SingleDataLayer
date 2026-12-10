"""Pruebas unitarias de las extensiones de SDL v2.7.0 (REQ-001 y REQ-002)."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import jsonschema

from poc.archify_adapter import generate_erd_ir
from poc.ontology_explorer import generate_explorer_html
from poc.sdl_engine import (
    ExecutionContext,
    ObjectQuery,
    OntologyValidationError,
    PruningGateError,
    SDLEngine,
    validate_ontology_invariants,
)

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT / "schemas" / "ontology.schema.json"
EXAMPLE_PATH = ROOT / "examples" / "ontology.example.json"
SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
EXAMPLE = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)


def _schema_valid(document: dict) -> bool:
    return not list(VALIDATOR.iter_errors(document))


def _write(document: dict, directory: Path, name: str = "ontology.json") -> Path:
    path = directory / name
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


class SchemaExtensionTests(unittest.TestCase):
    def test_01_primary_key_accepts_simple_and_composite(self) -> None:
        for key in ("orderId", ["orderId", "tenantId"], ["a", "b", "c"]):
            with self.subTest(key=key):
                doc = copy.deepcopy(EXAMPLE)
                doc["objectTypes"]["Order"]["primaryKey"] = key
                self.assertTrue(_schema_valid(doc))

    def test_02_primary_key_rejects_invalid_shapes(self) -> None:
        for key in ([], ["orderId"], ["orderId", "orderId"], ""):
            with self.subTest(key=key):
                doc = copy.deepcopy(EXAMPLE)
                doc["objectTypes"]["Order"]["primaryKey"] = key
                self.assertFalse(_schema_valid(doc))

    def test_03_standard_system_enum_is_extended(self) -> None:
        for system in ("GS1-EPCIS", "GS1", "schema.org", "ISO", "FHIR"):
            with self.subTest(system=system):
                doc = copy.deepcopy(EXAMPLE)
                prop = doc["objectTypes"]["Shipment"]["properties"]["packageGtin"]
                prop["standard"]["system"] = system
                self.assertTrue(_schema_valid(doc))
        doc = copy.deepcopy(EXAMPLE)
        doc["objectTypes"]["Shipment"]["properties"]["packageGtin"]["standard"]["system"] = "UNKNOWN"
        self.assertFalse(_schema_valid(doc))

    def test_04_fresh_column_accepts_null_and_rejects_empty(self) -> None:
        doc = copy.deepcopy(EXAMPLE)
        doc["bindings"]["iceberg-prod"]["Customer"]["freshnessColumn"] = None
        self.assertTrue(_schema_valid(doc))
        doc["bindings"]["iceberg-prod"]["Customer"]["freshnessColumn"] = ""
        self.assertFalse(_schema_valid(doc))

    def test_05_unbound_evidence_shape(self) -> None:
        evidence = {"reason": "Sin vista de presentación", "source": "STG.TABLE.COLUMN", "measuredOn": "2026-12-01"}
        doc = copy.deepcopy(EXAMPLE)
        doc["bindings"]["iceberg-prod"]["Order"]["unbound"] = ["taxBreakdown"]
        doc["bindings"]["iceberg-prod"]["Order"]["unboundEvidence"] = {
            "taxBreakdown": dict(evidence, rows=10, informed=3, scope="ventas", note="medido")
        }
        self.assertTrue(_schema_valid(doc))

        missing_date = copy.deepcopy(doc)
        del missing_date["bindings"]["iceberg-prod"]["Order"]["unboundEvidence"]["taxBreakdown"]["measuredOn"]
        self.assertFalse(_schema_valid(missing_date))

        extra_field = copy.deepcopy(doc)
        extra_field["bindings"]["iceberg-prod"]["Order"]["unboundEvidence"]["taxBreakdown"]["extra"] = 1
        self.assertFalse(_schema_valid(extra_field))


class InvariantAndEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_01_composite_primary_key_components_must_exist(self) -> None:
        doc = copy.deepcopy(EXAMPLE)
        doc["objectTypes"]["Order"]["primaryKey"] = ["orderId", "ghost"]
        codes = {i.code for i in validate_ontology_invariants(doc)}
        self.assertIn("UNKNOWN_PRIMARY_KEY", codes)

    def test_02_unbound_evidence_requires_unbound_entry(self) -> None:
        doc = copy.deepcopy(EXAMPLE)
        doc["bindings"]["iceberg-prod"]["Order"]["unboundEvidence"] = {
            "ghost": {"reason": "r", "source": "s", "measuredOn": "2026-12-01"}
        }
        codes = {i.code for i in validate_ontology_invariants(doc)}
        self.assertIn("UNKNOWN_UNBOUND_EVIDENCE", codes)

    def test_03_binding_env_selection(self) -> None:
        path = _write(EXAMPLE, self.tmp)
        self.assertEqual(SDLEngine(path, SCHEMA_PATH).binding_env, "iceberg-prod")
        self.assertEqual(SDLEngine(path, SCHEMA_PATH, binding_env="iceberg-prod").binding_env, "iceberg-prod")
        with self.assertRaises(OntologyValidationError):
            SDLEngine(path, SCHEMA_PATH, binding_env="entorno-inexistente")

    def test_04_composite_key_audit_rejects_duplicate_tuple(self) -> None:
        doc = copy.deepcopy(EXAMPLE)
        doc["objectTypes"]["Order"]["primaryKey"] = ["orderId", "tenantId"]
        engine = SDLEngine(_write(doc, self.tmp), SCHEMA_PATH)
        cols = engine.bindings["Order"]["columns"]
        row = {cols["orderId"]: "O-1", cols["tenantId"]: "T-1"}
        engine.create_wap_branch("wap_pk")
        engine.write_to_branch("wap_pk", "Order", [dict(row), dict(row)])
        ok, message = engine.audit_and_fast_forward("wap_pk", "Order")
        self.assertFalse(ok)
        self.assertIn("DUPLICATE_PRIMARY_KEY", message)

        engine.create_wap_branch("wap_pk_ok")
        engine.write_to_branch("wap_pk_ok", "Order", [{cols["orderId"]: "O-1", cols["tenantId"]: "T-1"}, {cols["orderId"]: "O-1", cols["tenantId"]: "T-2"}])
        ok, _ = engine.audit_and_fast_forward("wap_pk_ok", "Order")
        self.assertTrue(ok)

    def test_05_null_freshness_column_is_static_governance(self) -> None:
        doc = copy.deepcopy(EXAMPLE)
        doc["bindings"]["iceberg-prod"]["Customer"]["freshnessColumn"] = None
        engine = SDLEngine(_write(doc, self.tmp), SCHEMA_PATH)
        ctx = ExecutionContext(actor_type="agent", actor_id="a", tenant_id="t")
        result = engine.check_freshness("Customer", ctx, reference_time_utc=datetime(2026, 12, 5, tzinfo=timezone.utc))
        self.assertIsNone(result["latestTimestampUtc"])
        self.assertTrue(result["withinSla"])
        self.assertEqual(result["status"], "healthy")

    def test_06_query_plan_tolerates_null_freshness_on_large_table(self) -> None:
        doc = copy.deepcopy(EXAMPLE)
        doc["objectTypes"]["Order"]["largeTable"] = True
        doc["bindings"]["iceberg-prod"]["Order"]["freshnessColumn"] = None
        engine = SDLEngine(_write(doc, self.tmp), SCHEMA_PATH)
        ctx = ExecutionContext(actor_type="agent", actor_id="a", tenant_id="t")
        with self.assertRaises(PruningGateError):
            engine.fetch(ObjectQuery(object_type="Order", limit=5), ctx)

    def test_07_erd_supports_more_than_thirteen_entities_per_group(self) -> None:
        doc = copy.deepcopy(EXAMPLE)
        for idx in range(20):
            name = f"Item{idx:02d}"
            doc["objectTypes"][name] = {
                "label": name,
                "owner": "steward@example.org",
                "freshnessSlaMinutes": 60,
                "primaryKey": "id",
                "group": "commercial",
                "properties": {"id": {"type": "string", "sensitivity": "internal"}},
            }
            doc["bindings"]["iceberg-prod"][name] = {
                "catalog": "lake",
                "namespace": "commercial",
                "table": name.lower(),
                "freshnessColumn": None,
                "columns": {"id": f"id_{idx}"},
                "unbound": [],
            }
        ir = generate_erd_ir(doc, redact_physical_bindings=True)
        cells = [(e["row"], e["col"]) for e in ir["entities"]]
        self.assertTrue(all(0 <= r <= 12 and 0 <= c <= 12 for r, c in cells))
        self.assertEqual(len(set(cells)), len(cells))

    def test_08_erd_and_explorer_mark_composite_primary_key(self) -> None:
        doc = copy.deepcopy(EXAMPLE)
        doc["objectTypes"]["Order"]["primaryKey"] = ["orderId", "tenantId"]
        path = _write(doc, self.tmp)
        ir = generate_erd_ir(doc, redact_physical_bindings=True)
        order = next(e for e in ir["entities"] if e["label"] == "Order")
        pk_attrs = {a["name"] for a in order["attributes"] if "pk" in (a.get("key") if isinstance(a.get("key"), list) else [a.get("key")])}
        self.assertEqual(pk_attrs, {"orderId", "tenantId"})
        html_doc = generate_explorer_html(path, schema_path=SCHEMA_PATH, locale="es")
        self.assertIn("orderId+tenantId", html_doc)


if __name__ == "__main__":
    unittest.main()
