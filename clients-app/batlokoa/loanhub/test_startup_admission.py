"""Pure ordering/redaction checks; actual storage gates use disposable CI."""
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from loanhub.customer_bootstrap import _admit_storage


class StartupAdmissionTest(IsolatedAsyncioTestCase):
    def setUp(self):
        self.customer = SimpleNamespace(pool=object(), schema="customer_fixture", role="customer_login",
                                        vault=SimpleNamespace(_connect=object()))
        self.staff = SimpleNamespace(sessions=SimpleNamespace(_connect=object()),
                                     registration=SimpleNamespace(expected_schema="staff_fixture",
                                                                  expected_role="staff_login"))
        self.checks = [
            AsyncMock(return_value=SimpleNamespace(ready=True)),
            AsyncMock(return_value=SimpleNamespace(ready=True)),
            AsyncMock(return_value=SimpleNamespace(ready=True)),
            Mock(return_value=SimpleNamespace(ready=True)),
        ]

    def patches(self):
        return patch.multiple(
            "loanhub.persistence_preflight",
            inspect_persistence_schema=self.checks[0],
            inspect_runtime_permissions=self.checks[1],
            inspect_storage_pair=self.checks[2],
            inspect_staff_runtime=self.checks[3],
        )

    async def test_exact_pool_and_distinct_sync_identities(self):
        with self.patches():
            await _admit_storage(self.customer, self.staff)
        self.checks[0].assert_awaited_once_with(self.customer.pool, schema=self.customer.schema)
        self.checks[1].assert_awaited_once_with(self.customer.pool, schema=self.customer.schema,
                                               expected_role=self.customer.role)
        self.checks[2].assert_awaited_once_with(self.customer.pool, self.customer.vault._connect,
                                               schema=self.customer.schema,
                                               expected_async_role=self.customer.role,
                                               expected_sync_role=self.customer.role)
        self.checks[3].assert_called_once_with(self.staff.sessions._connect, schema="staff_fixture",
                                              expected_role="staff_login")

    async def test_each_negative_gate_blocks_later_checks(self):
        for failed in range(len(self.checks)):
            with self.subTest(failed=failed):
                for check in self.checks:
                    check.reset_mock()
                    check.return_value = SimpleNamespace(ready=True)
                self.checks[failed].return_value = SimpleNamespace(ready=False)
                with self.patches():
                    with self.assertRaisesRegex(RuntimeError, "^Independent storage admission failed$"):
                        await _admit_storage(self.customer, self.staff)
                for check in self.checks[:failed + 1]:
                    check.assert_called_once()
                for check in self.checks[failed + 1:]:
                    check.assert_not_called()

    async def test_unexpected_report_and_connection_errors_are_redacted(self):
        for value in (SimpleNamespace(ready=1), None):
            self.checks[0].return_value = value
            with self.patches():
                with self.assertRaisesRegex(RuntimeError, "^Independent storage admission failed$"):
                    await _admit_storage(self.customer, self.staff)
        self.checks[0].side_effect = OSError("synthetic private host and credential")
        with self.patches():
            with self.assertRaisesRegex(RuntimeError, "^Independent storage admission failed$") as error:
                await _admit_storage(self.customer, self.staff)
        self.assertTrue(error.exception.__suppress_context__)
        self.assertIsNone(error.exception.__cause__)
