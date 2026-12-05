"""
Single Data Layer (SDL) — Verification Test Suite (5 Levels)
Author: David Sanz
"""

import unittest
from pathlib import Path

from poc.sdl_engine import ExecutionContext, ObjectQuery, SDLEngine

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
                    "cust_email": "alice@example.org",
                    "gross_total": "150.00",
                    "updated_at": "2026-12-05T10:00:00Z",
                },
                {
                    "order_id": "ORD-200",
                    "tenant_id": "tenant-b",
                    "cust_email": "bob@example.org",
                    "gross_total": "220.00",
                    "updated_at": "2026-12-05T10:05:00Z",
                },
            ],
            shipments=[],
        )

    def test_1_governed_query_rls_and_pii_masking(self) -> None:
        ctx = ExecutionContext(actor_type="agent", actor_id="agent-1", tenant_id="tenant-a")
        res = self.engine.fetch(
            ObjectQuery(object_type="Order", properties=["orderId", "customerEmail", "totalAmount"]),
            ctx,
        )
        self.assertEqual(res["rowCount"], 1)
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


if __name__ == "__main__":
    unittest.main()
