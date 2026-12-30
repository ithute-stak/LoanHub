"""Pure structural catalog fixtures; real catalog proof runs in isolated CI."""
import unittest
from unittest.mock import AsyncMock
from types import SimpleNamespace

from loanhub.persistence_preflight import COLUMNS, KEYS, evaluate_catalog, inspect_persistence_schema


def fixture(schema="fixture"):
    rows = [dict(relation=relation, column_name=column, data_type=typ, not_null=required)
            for relation, columns in COLUMNS.items() for column, (typ, required) in columns.items()]
    keys = [dict(relation=relation, kind=kind, columns=cols, target=target,
                 target_schema=schema if target else None, target_columns=target_cols, on_delete=delete)
            for relation, kind, cols, target, target_cols, delete in KEYS]
    return rows, keys


class CatalogTest(unittest.IsolatedAsyncioTestCase):
    def test_grant_table_required_and_semantic_keys(self):
        rows, keys = fixture()
        self.assertTrue(evaluate_catalog("fixture", rows, keys).ready)
        report = evaluate_catalog("fixture", [r for r in rows if r["relation"] != "customer_grants"],
                                  [k for k in keys if k["relation"] != "customer_grants"])
        self.assertFalse(report.ready)
        self.assertEqual(report.missing_relations, ("customer_grants",))
        self.assertIn("customer_grants:p(link_id,central_sid)", report.missing_keys)
        for key, field, wrong in ((-2, "columns", ("central_sid",)),
                                  (-1, "target_schema", "another"),
                                  (-1, "target_columns", ("borrower_id",)),
                                  (-1, "on_delete", "a")):
            changed = [dict(k) for k in keys]
            changed[key][field] = wrong
            self.assertFalse(evaluate_catalog("fixture", rows, changed).ready)

    def test_encrypted_payload_and_expiry_types(self):
        for field, value in (("data_type", "text"), ("not_null", False)):
            rows, keys = fixture()
            next(r for r in rows if r["relation"] == "customer_grants" and
                 r["column_name"] == "encrypted_payload")[field] = value
            report = evaluate_catalog("fixture", rows, keys)
            self.assertEqual(report.invalid_columns, ("customer_grants.encrypted_payload",))
            self.assertFalse(report.ready)

    async def test_snapshot_is_read_only_and_faults_are_redacted(self):
        rows, keys = fixture()

        class Context:
            def __init__(self, value):
                self.value = value
            async def __aenter__(self):
                return self.value
            async def __aexit__(self, *args):
                return False

        def transaction(**kwargs):
            self.assertEqual(kwargs, {"isolation": "repeatable_read", "readonly": True})
            return Context(None)

        conn = SimpleNamespace(transaction=transaction, fetch=AsyncMock(side_effect=[rows, keys]))
        pool = SimpleNamespace(acquire=lambda: Context(conn))
        report = await inspect_persistence_schema(pool, schema="fixture")
        self.assertTrue(report.ready)
        self.assertEqual(conn.fetch.await_count, 2)
        for call in conn.fetch.await_args_list:
            self.assertEqual(call.args[1:], ("fixture", list(COLUMNS)))
            self.assertIn("pg_catalog.", call.args[0])
        conn.fetch.side_effect = RuntimeError("private synthetic diagnostic")
        failed = await inspect_persistence_schema(pool, schema="fixture")
        self.assertFalse(failed.ready)
        self.assertFalse(failed.catalog_available)
        self.assertNotIn("private", repr(failed))
        with self.assertRaises(ValueError):
            await inspect_persistence_schema(pool, schema="invalid;sql")
