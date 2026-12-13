import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from database import (
    DATA_DIR,
    ResetConfirmationRequired,
    connect_database,
    import_initial_data,
    reset_database,
    table_counts,
)


class DatabaseImportTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temporary_directory.name) / "test.sqlite3"

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_import_counts_messages_and_foreign_keys(self):
        counts = import_initial_data(self.database_path, DATA_DIR)
        self.assertEqual(counts["orders"], 16)
        self.assertEqual(counts["order_items"], 17)
        self.assertEqual(counts["cases"], 16)
        self.assertEqual(counts["case_messages"], 16)
        self.assertEqual(counts["return_history"], 4)

        with closing(connect_database(self.database_path)) as connection:
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_reimport_is_idempotent_and_preserves_work(self):
        import_initial_data(self.database_path, DATA_DIR)
        with closing(connect_database(self.database_path)) as connection:
            connection.execute(
                """
                UPDATE cases
                SET status = 'AWAITING_DECISION', context_version = 3
                WHERE case_id = 'RC-6001'
                """
            )
            connection.execute(
                """
                INSERT INTO manager_decisions (
                    decision_id, case_id, manager_id, action, selected_route,
                    reason, context_version, created_at
                ) VALUES (
                    'DECISION-TEST', 'RC-6001', 'manager-test', 'OVERRIDE',
                    'RECOMMEND_APPROVE', 'Test decision', 3, '2026-09-10T12:00:00+03:00'
                )
                """
            )
            connection.execute(
                """
                INSERT INTO audit_log (
                    occurred_at, actor, action, case_id,
                    context_version_before, context_version_after
                ) VALUES (
                    '2026-09-10T12:00:00+03:00', 'manager-test',
                    'TEST_DECISION', 'RC-6001', 2, 3
                )
                """
            )
            connection.commit()

        counts = import_initial_data(self.database_path, DATA_DIR)
        self.assertEqual(counts["orders"], 16)
        self.assertEqual(counts["order_items"], 17)
        self.assertEqual(counts["cases"], 16)
        self.assertEqual(counts["case_messages"], 16)
        self.assertEqual(counts["return_history"], 4)
        self.assertEqual(counts["manager_decisions"], 1)
        self.assertEqual(counts["audit_log"], 1)

        with closing(connect_database(self.database_path)) as connection:
            case = connection.execute(
                "SELECT status, context_version FROM cases WHERE case_id = 'RC-6001'"
            ).fetchone()
            self.assertEqual(tuple(case), ("AWAITING_DECISION", 3))

    def test_reset_requires_confirmation_and_restores_seed_state(self):
        import_initial_data(self.database_path, DATA_DIR)
        with self.assertRaises(ResetConfirmationRequired):
            reset_database(self.database_path, DATA_DIR)

        with closing(connect_database(self.database_path)) as connection:
            connection.execute(
                "UPDATE cases SET status = 'RETURN_AUTHORIZED' WHERE case_id = 'RC-6001'"
            )
            connection.execute(
                """
                INSERT INTO case_messages (case_id, author_role, body, created_at, source)
                VALUES ('RC-6001', 'CUSTOMER', 'New information', '2026-09-11T09:00:00+03:00', 'CLIENT_PAGE')
                """
            )
            connection.execute(
                """
                INSERT INTO manager_decisions (
                    decision_id, case_id, manager_id, action, selected_route,
                    context_version, created_at
                ) VALUES (
                    'DECISION-RESET-TEST', 'RC-6001', 'manager-test',
                    'TEST', 'MANUAL_REVIEW', 1, '2026-09-11T09:00:00+03:00'
                )
                """
            )
            connection.execute(
                """
                INSERT INTO audit_log (occurred_at, actor, action, case_id)
                VALUES ('2026-09-11T09:00:00+03:00', 'manager-test', 'TEST', 'RC-6001')
                """
            )
            connection.commit()

        counts = reset_database(self.database_path, DATA_DIR, confirm=True)
        self.assertEqual(counts["orders"], 16)
        self.assertEqual(counts["order_items"], 17)
        self.assertEqual(counts["cases"], 16)
        self.assertEqual(counts["case_messages"], 16)
        self.assertEqual(counts["return_history"], 4)
        self.assertEqual(counts["manager_decisions"], 0)
        self.assertEqual(counts["return_authorizations"], 0)
        self.assertEqual(counts["audit_log"], 0)

        with closing(connect_database(self.database_path)) as connection:
            case = connection.execute(
                "SELECT status, context_version FROM cases WHERE case_id = 'RC-6001'"
            ).fetchone()
            self.assertEqual(tuple(case), ("OPEN", 1))

    def test_database_constraints_reject_invalid_links_and_duplicate_authorizations(self):
        import_initial_data(self.database_path, DATA_DIR)
        with closing(connect_database(self.database_path)) as connection:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    """
                    INSERT INTO order_items (
                        order_number, line_id, sku, name, category, quantity, price_rub
                    ) VALUES ('UNKNOWN', '1', 'SKU', 'Item', 'HOME_GOODS', 1, 100)
                    """
                )

            connection.execute(
                """
                INSERT INTO return_authorizations (authorization_id, case_id, created_at)
                VALUES ('AUTH-1', 'RC-6001', '2026-09-10T12:00:00+03:00')
                """
            )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    """
                    INSERT INTO return_authorizations (authorization_id, case_id, created_at)
                    VALUES ('AUTH-2', 'RC-6001', '2026-09-10T12:01:00+03:00')
                    """
                )

            connection.execute(
                """
                INSERT INTO return_authorization_items (
                    authorization_id, order_number, line_id, reason_code, reason_key
                ) VALUES ('AUTH-1', 'SC-84721', '1', 'NOT_SUITABLE', 'size-too-large')
                """
            )
            connection.execute(
                """
                INSERT INTO cases (
                    case_id, status, opened_at, channel, sender_name, order_number, subject
                ) VALUES (
                    'RC-TEST-SECOND', 'OPEN', '2026-09-10T12:00:00+03:00',
                    'test', 'Test', 'SC-84721', 'Second case'
                )
                """
            )
            connection.execute(
                """
                INSERT INTO return_authorizations (authorization_id, case_id, created_at)
                VALUES ('AUTH-3', 'RC-TEST-SECOND', '2026-09-10T12:02:00+03:00')
                """
            )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    """
                    INSERT INTO return_authorization_items (
                        authorization_id, order_number, line_id, reason_code, reason_key
                    ) VALUES ('AUTH-3', 'SC-84721', '1', 'NOT_SUITABLE', 'size-too-large')
                    """
                )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    """
                    INSERT INTO case_facts (
                        case_id, item_line_id, fact_key, value_type, value, created_at
                    ) VALUES (
                        'RC-6001', 'NOT-AN-ORDER-ITEM', 'item_damaged',
                        'ENUM', 'UNKNOWN', '2026-09-10T12:00:00+03:00'
                    )
                    """
                )

            connection.commit()

    def test_database_reopens_with_persisted_seed_data(self):
        import_initial_data(self.database_path, DATA_DIR)
        with closing(connect_database(self.database_path)) as connection:
            reopened_counts = table_counts(connection)
        self.assertEqual(reopened_counts["orders"], 16)
        self.assertEqual(reopened_counts["case_messages"], 16)


if __name__ == "__main__":
    unittest.main()
