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


def permission_fixture():
    from loanhub.persistence_preflight import (
        _ROLE_EXPECT, _RUNTIME_COLUMNS, _TABLE_PRIVILEGES, _COLUMN_PRIVILEGES,
    )
    role = dict(_ROLE_EXPECT)
    tables = [
        dict(relation=relation, owns_relation=False,
             rls_active=relation == "customer_account_links",
             **{p: p == "delete" and relation == "oidc_login_transactions"
                for p in _TABLE_PRIVILEGES})
        for relation in COLUMNS
    ]
    columns = [
        dict(relation=relation, column_name=column,
             **{p: column in _RUNTIME_COLUMNS[relation].get(p, ())
                for p in _COLUMN_PRIVILEGES})
        for relation, specs in COLUMNS.items() for column in specs
    ]
    return role, tables, columns


class RuntimePermissionTest(unittest.IsolatedAsyncioTestCase):
    def test_effective_permissions_require_exact_reviewed_scope(self):
        from loanhub.persistence_preflight import evaluate_runtime_permissions
        role, tables, columns = permission_fixture()
        self.assertTrue(evaluate_runtime_permissions(role, tables, columns).ready)
        for flag in role:
            changed = {**role, flag: not role[flag]}
            result = evaluate_runtime_permissions(changed, tables, columns)
            self.assertFalse(result.ready)
            self.assertEqual(result.unsafe_role, (flag,))
        for column, flag, value, result_field, code in (
            ("proof_sha256", "select", True, "excess_access", "customer_account_links.proof_sha256:select"),
            ("borrower_id", "update", True, "excess_access", "customer_account_links.borrower_id:update"),
            ("encrypted_payload", "select", False, "missing_access", "customer_grants.encrypted_payload:select"),
            ("revoked_at", "delegate", True, "excess_access", "customer_grants.revoked_at:delegate"),
        ):
            relation = "customer_account_links" if column in ("proof_sha256", "borrower_id") else "customer_grants"
            modified = [dict(r) for r in columns]
            next(r for r in modified if r["relation"] == relation and r["column_name"] == column)[flag] = value
            report = evaluate_runtime_permissions(role, tables, modified)
            self.assertFalse(report.ready)
            self.assertIn(code, getattr(report, result_field))
        # No table ownership, erasure, trigger installation or maintenance.
        for flag in ("owns_relation", "delete", "truncate", "trigger", "references", "maintain", "delegate"):
            modified = [dict(r) for r in tables]
            next(r for r in modified if r["relation"] == "customer_grants")[flag] = True
            self.assertFalse(evaluate_runtime_permissions(role, modified, columns).ready)
        modified = [dict(r) for r in tables]
        next(r for r in modified if r["relation"] == "customer_account_links")["rls_active"] = False
        self.assertEqual(evaluate_runtime_permissions(role, modified, columns).inactive_rls,
                         ("customer_account_links",))
        missing = evaluate_runtime_permissions(role, [r for r in tables if r["relation"] != "customer_grants"], columns)
        self.assertFalse(missing.ready)
        self.assertEqual(missing.missing_relations, ("customer_grants",))
        # Column added after review: avoid exposing its actual name in reports.
        extra = {**columns[-1], "column_name": "synthetic_unreviewed_sensitive_column", "select": True}
        report = evaluate_runtime_permissions(role, tables, [*columns, extra])
        self.assertFalse(report.ready)
        self.assertIn("customer_grants:unreviewed_column", report.excess_access)
        self.assertNotIn(extra["column_name"], repr(report))

    async def test_runtime_probe_read_only_same_login_and_redacted_failures(self):
        from loanhub.persistence_preflight import inspect_runtime_permissions, ROLE_SQL, TABLE_PRIV_SQL, COLUMN_PRIV_SQL
        role, tables, columns = permission_fixture()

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

        conn = SimpleNamespace(transaction=transaction, fetchrow=AsyncMock(return_value=role),
                               fetch=AsyncMock(side_effect=[tables, columns]))
        pool = SimpleNamespace(acquire=lambda: Context(conn))
        report = await inspect_runtime_permissions(pool, schema="fixture", expected_role="runtime")
        self.assertTrue(report.ready)
        conn.fetchrow.assert_awaited_once_with(ROLE_SQL, "fixture", "runtime")
        self.assertEqual([c.args for c in conn.fetch.await_args_list],
                         [(TABLE_PRIV_SQL, "fixture", list(COLUMNS)),
                          (COLUMN_PRIV_SQL, "fixture", list(COLUMNS))])
        conn.fetchrow.side_effect = RuntimeError("private host or credential")
        report = await inspect_runtime_permissions(pool, schema="fixture", expected_role="runtime")
        self.assertFalse(report.catalog_available)
        self.assertNotIn("private", repr(report))
        with self.assertRaises(ValueError):
            await inspect_runtime_permissions(pool, schema="fixture", expected_role="invalid;sql")


class StaffRuntimePermissionTest(unittest.TestCase):
    def test_staff_relation_binding_and_immutable_runtime_acl(self):
        from loanhub.persistence_preflight import (
            STAFF_COLUMNS, STAFF_RELATION, _ROLE_EXPECT, _TABLE_PRIVILEGES,
            _COLUMN_PRIVILEGES, evaluate_staff_runtime, inspect_staff_runtime,
        )
        role = dict(_ROLE_EXPECT)
        path = dict(schemas=["pg_catalog", "staff_fixture"], expected_relation=True, temporary=False)
        structure = [dict(relation=STAFF_RELATION, column_name=name, data_type=typ, not_null=required)
                     for name, (typ, required) in STAFF_COLUMNS.items()]
        keys = [dict(relation=STAFF_RELATION, kind="p", columns=("session_digest",))]
        tables = [dict(relation=STAFF_RELATION, owns_relation=False,
                       **{p: p == "delete" for p in _TABLE_PRIVILEGES})]
        columns = [dict(relation=STAFF_RELATION, column_name=name,
                        **{p: p == "insert" or (p == "select" and name != "issued_at")
                           for p in _COLUMN_PRIVILEGES})
                   for name in STAFF_COLUMNS]

        def check(**changes):
            return evaluate_staff_runtime("staff_fixture", **{
                "role": role, "path": path, "structure": structure, "keys": keys,
                "tables": tables, "columns": columns, **changes})

        self.assertTrue(check().ready)
        for change, code in (({"schemas": ["pg_catalog", "public", "staff_fixture"]}, "search_path"),
                             ({"expected_relation": False}, "resolved_relation"),
                             ({"temporary": True}, "temporary_schema")):
            report = check(path={**path, **change})
            self.assertFalse(report.ready)
            self.assertIn(code, report.invalid_binding)
        self.assertIn("primary_key", check(keys=[]).invalid_structure)
        self.assertIn("delete", check(tables=[{**tables[0], "delete": False}]).missing_access)
        for name, privilege, expected in (
            ("issued_at", "select", "issued_at:select"),
            ("expires_at", "update", "expires_at:update"),
            ("encrypted_record", "delegate", "encrypted_record:delegate"),
        ):
            changed = [dict(r) for r in columns]
            next(r for r in changed if r["column_name"] == name)[privilege] = True
            self.assertIn(expected, check(columns=changed).excess_access)
        self.assertIn("member_of_role", check(role={**role, "member_of_role": True}).unsafe_role)
        self.assertFalse(inspect_staff_runtime(lambda: (_ for _ in ()).throw(
            RuntimeError("private synthetic host")), schema="staff_fixture", expected_role="runtime").ready)
        with self.assertRaises(ValueError):
            inspect_staff_runtime(lambda: None, schema="invalid;sql", expected_role="runtime")


class RecoveryStateTest(unittest.TestCase):
    def test_empty_snapshot_requires_visible_complete_relations(self):
        from contextlib import nullcontext
        from unittest.mock import MagicMock
        from loanhub.persistence_preflight import (
            inspect_recovery_state, RECOVERY_EPHEMERAL, RECOVERY_RELATION_SQL,
        )
        relations = RECOVERY_EPHEMERAL["customer"]

        def check(*, present=relations, values=(False, False, False), fault=None):
            conn = MagicMock()
            conn.transaction.return_value = nullcontext()
            catalog = SimpleNamespace(fetchall=lambda: [(r,) for r in present])
            conn.execute.side_effect = [
                None, None, catalog,
                *([fault] if fault else [SimpleNamespace(fetchone=lambda v=v: (v,)) for v in values])
            ]
            result = inspect_recovery_state(lambda: nullcontext(conn), schema="fixture", scope="customer")
            self.assertEqual(conn.execute.call_args_list[0].args,
                             ("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY",))
            self.assertEqual(conn.execute.call_args_list[1].args, ("SET LOCAL row_security=off",))
            self.assertEqual(conn.execute.call_args_list[2].args,
                             (RECOVERY_RELATION_SQL, ("fixture", list(relations))))
            return result

        self.assertTrue(check().ready)
        self.assertEqual(check(values=(True, False, True)).nonempty_relations,
                         ("customer_sessions", "customer_grants"))
        self.assertEqual(check(present=relations[:-1]).missing_relations, ("customer_grants",))
        hidden = check(fault=RuntimeError("private synthetic RLS error"))
        self.assertFalse(hidden.inspection_available)
        self.assertNotIn("private", repr(hidden))
        self.assertFalse(check(values=(None, False, False)).ready)
        for schema, scope in (("bad;sql", "customer"), ("pg_catalog", "staff"), ("fixture", "anything")):
            with self.assertRaises(ValueError):
                inspect_recovery_state(lambda: None, schema=schema, scope=scope)


class StoragePairTest(unittest.IsolatedAsyncioTestCase):
    async def test_pair_admission_and_catalog_are_fail_closed(self):
        from loanhub.persistence_preflight import (
            COLUMNS, _pair_catalog, _pair_failure, inspect_storage_pair,
        )
        identity = dict(effective_role="fixture_runtime", login_role="fixture_runtime",
                        in_recovery=False, read_only=True)
        self.assertIsNone(_pair_failure(identity, "fixture_runtime"))
        self.assertEqual(_pair_failure(None, "fixture_runtime"), "catalog_unavailable")
        for field, wrong in (("effective_role", "different"), ("login_role", "different")):
            self.assertEqual(_pair_failure({**identity, field: wrong}, "fixture_runtime"),
                             "login_identity")
        for field, wrong in (("in_recovery", True), ("read_only", False)):
            self.assertEqual(_pair_failure({**identity, field: wrong}, "fixture_runtime"),
                             "transaction_or_replica")
        rows = [dict(relation=name, relation_oid=i+1, schema_oid=100)
                for i, name in enumerate(COLUMNS)]
        self.assertEqual(set(_pair_catalog(rows)), set(COLUMNS))
        self.assertIsNone(_pair_catalog(rows[:-1]))
        self.assertIsNone(_pair_catalog([*rows, rows[0]]))
        pool = SimpleNamespace(acquire=lambda: None)
        for config in (dict(schema="bad;sql"), dict(schema="pg_catalog"),
                       dict(expected_async_role="bad-role")):
            args = {"schema": "fixture", "expected_async_role": "fixture_runtime",
                    "expected_sync_role": "fixture_runtime", **config}
            with self.assertRaises(ValueError):
                await inspect_storage_pair(pool, lambda: None, **args)
        def unavailable():
            raise RuntimeError("synthetic private connection diagnostic")
        result = await inspect_storage_pair(pool, unavailable, schema="fixture",
            expected_async_role="fixture_runtime", expected_sync_role="fixture_runtime")
        self.assertFalse(result.ready)
        self.assertEqual(result.failure, "inspection_unavailable")
        self.assertNotIn("private", repr(result))
