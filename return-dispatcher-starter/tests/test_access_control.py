import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from app import CUSTOMER, MANAGER, create_app
from database import DATA_DIR, connect_database, import_initial_data


class AccessControlTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temporary_directory.name) / "access.sqlite3"
        import_initial_data(self.database_path, DATA_DIR)
        with closing(connect_database(self.database_path)) as connection:
            connection.execute(
                """
                INSERT INTO case_messages (case_id, author_role, body, created_at, source)
                VALUES (
                    'RC-6001', 'MANAGER', 'Уточните состояние товара.',
                    '2026-09-10T10:00:00+03:00', 'MANAGER_DIALOG'
                )
                """
            )
            connection.execute(
                """
                INSERT INTO case_messages (case_id, author_role, body, created_at, source)
                VALUES (
                    'RC-6001', 'MANAGER', 'Внутренняя заметка.',
                    '2026-09-10T10:01:00+03:00', 'CLIENT_PAGE'
                )
                """
            )
            connection.execute(
                """
                INSERT INTO audit_log (occurred_at, actor, action, case_id, details_json)
                VALUES (
                    '2026-09-10T10:02:00+03:00', 'manager', 'INTERNAL_NOTE',
                    'RC-6001', '{"note":"Внутренние данные"}'
                )
                """
            )
            connection.execute(
                """
                INSERT INTO analysis_runs (
                    run_id, case_id, context_version, policy_version,
                    model_result_json, server_validation_json, status, created_at
                ) VALUES (
                    'RUN-TEST', 'RC-6001', 1, '2.4',
                    '{"manager_note":"Не показывать клиенту"}',
                    '{"status":"PASS"}', 'COMPLETED', '2026-09-10T10:03:00+03:00'
                )
                """
            )
            connection.commit()

        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-secret-key",
                "DATABASE_PATH": str(self.database_path),
                "CUSTOMER_DEMO_CASE_ID": "RC-6001",
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.temporary_directory.cleanup()

    def switch_role(self, role):
        return self.client.post("/api/session/role", json={"role": role})

    def test_allowed_roles_switch_and_persist_in_session(self):
        response = self.switch_role(CUSTOMER)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["role"], CUSTOMER)
        self.assertTrue(response.get_json()["customer_case_bound"])

        session_response = self.client.get("/api/session")
        self.assertEqual(session_response.status_code, 200)
        self.assertEqual(session_response.get_json()["role"], CUSTOMER)

        response = self.switch_role(MANAGER)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/api/session").get_json()["role"], MANAGER)

    def test_unknown_role_is_rejected_without_changing_session(self):
        self.assertEqual(self.switch_role(CUSTOMER).status_code, 200)
        response = self.switch_role("ADMIN")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get("/api/session").get_json()["role"], CUSTOMER)

    def test_role_switch_requires_exact_json_shape(self):
        response = self.client.post(
            "/api/session/role",
            json={"role": MANAGER, "case_id": "RC-6002"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(self.client.get("/api/session").get_json()["role"])

    def test_role_switch_rejects_non_string_and_unavailable_demo_case(self):
        response = self.client.post("/api/session/role", json={"role": ["MANAGER"]})
        self.assertEqual(response.status_code, 400)

        unconfigured_app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-secret-key",
                "DATABASE_PATH": str(self.database_path),
                "CUSTOMER_DEMO_CASE_ID": None,
            }
        )
        response = unconfigured_app.test_client().post(
            "/api/session/role",
            json={"role": CUSTOMER},
        )
        self.assertEqual(response.status_code, 503)

    def test_manager_can_get_queue_and_full_case(self):
        self.assertEqual(self.switch_role(MANAGER).status_code, 200)

        queue_response = self.client.get("/api/cases")
        self.assertEqual(queue_response.status_code, 200)
        queue = queue_response.get_json()["cases"]
        self.assertEqual(len(queue), 16)
        self.assertEqual(
            set(queue[0]),
            {"case_id", "status", "opened_at", "subject", "order_number"},
        )

        case_response = self.client.get("/api/cases/RC-6001")
        self.assertEqual(case_response.status_code, 200)
        details = case_response.get_json()
        self.assertEqual(details["view"], MANAGER)
        self.assertEqual(details["case"]["sender_name"], "Елена Морозова")
        self.assertEqual(details["order"]["order_number"], "SC-84721")
        self.assertEqual(len(details["items"]), 1)
        self.assertEqual(len(details["return_history"]), 0)
        self.assertEqual(details["analysis_runs"][0]["run_id"], "RUN-TEST")
        self.assertIn("manager_decisions", details)
        self.assertIn("audit_log", details)
        history_case = self.client.get("/api/cases/RC-6005").get_json()
        self.assertEqual(history_case["return_history"][0]["record_id"], "RH-5887")

    def test_customer_gets_only_allowed_case_data_and_published_messages(self):
        self.assertEqual(self.switch_role(CUSTOMER).status_code, 200)

        response = self.client.get("/api/cases/RC-6001")
        self.assertEqual(response.status_code, 200)
        details = response.get_json()
        self.assertEqual(details["view"], CUSTOMER)
        self.assertEqual(details["case"]["case_id"], "RC-6001")
        self.assertEqual(details["order"]["order_number"], "SC-84721")
        self.assertEqual(details["order"]["items"][0]["name"], "Льняная рубашка «Альта», размер M, сосновый")
        bodies = [message["body"] for message in details["messages"]]
        self.assertIn("Добрый день. Получила рубашку", bodies[0])
        self.assertIn("Уточните состояние товара.", bodies)
        self.assertNotIn("Внутренняя заметка.", bodies)

        serialized = json.dumps(details, ensure_ascii=False)
        for forbidden_key in (
            "sender_name",
            "channel",
            "analysis_runs",
            "server_validation",
            "manager_decisions",
            "audit_log",
            "return_history",
            "manager_note",
            "Внутренние данные",
        ):
            self.assertNotIn(forbidden_key, serialized)

    def test_customer_cannot_read_other_case_or_manager_queue(self):
        self.assertEqual(self.switch_role(CUSTOMER).status_code, 200)
        self.assertEqual(self.client.get("/api/cases/RC-6002").status_code, 404)
        self.assertEqual(self.client.get("/api/cases").status_code, 403)

    def test_request_parameters_and_headers_cannot_change_role(self):
        self.assertEqual(self.switch_role(CUSTOMER).status_code, 200)

        response = self.client.get(
            "/api/cases?role=MANAGER",
            headers={"X-Role": MANAGER},
        )
        self.assertEqual(response.status_code, 403)

        response = self.client.get(
            "/api/cases/RC-6002?role=MANAGER",
            headers={"X-Role": MANAGER},
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.get("/api/session").get_json()["role"], CUSTOMER)

        response = self.client.post(
            "/api/cases",
            json={"role": MANAGER, "case_id": "RC-6002"},
            headers={"X-Role": MANAGER},
        )
        self.assertEqual(response.status_code, 405)
        self.assertEqual(self.client.get("/api/session").get_json()["role"], CUSTOMER)

    def test_unknown_session_role_has_no_api_permissions(self):
        with self.client.session_transaction() as browser_session:
            browser_session["role"] = "ADMIN"

        self.assertEqual(self.client.get("/api/cases").status_code, 403)
        self.assertEqual(self.client.get("/api/cases/RC-6001").status_code, 403)

        with self.client.session_transaction() as browser_session:
            browser_session["role"] = [MANAGER]
        self.assertEqual(self.client.get("/api/cases").status_code, 403)

    def test_existing_home_page_still_renders(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Обработка возвратов", response.get_data(as_text=True))

    def test_manager_only_operations_are_not_available_to_customer(self):
        self.assertEqual(self.switch_role(CUSTOMER).status_code, 200)
        self.assertEqual(
            self.client.post("/api/cases/RC-6001").status_code,
            405,
        )


if __name__ == "__main__":
    unittest.main()
