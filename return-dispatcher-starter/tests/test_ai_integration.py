import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from urllib.error import URLError
from unittest.mock import patch

from app import MANAGER, create_app
from database import DATA_DIR, connect_database, import_initial_data

from test_ai_client import _provider_response


def _model_result():
    return {
        "proposed_route": "MANUAL_REVIEW",
        "item_claims": [],
        "fact_claims": [],
        "risk_claims": [
            {
                "type": "OTHER",
                "description": "Требуется ручная оценка.",
                "item_line_id": None,
                "fact_keys": [],
            }
        ],
    }


def _api_response(model_result):
    return _provider_response(json.dumps(model_result, ensure_ascii=False))


class AIAnalysisIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temporary_directory.name) / "analysis.sqlite3"
        import_initial_data(self.database_path, DATA_DIR)
        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "isolated-test-key",
                "DATABASE_PATH": str(self.database_path),
                "CUSTOMER_DEMO_CASE_ID": "RC-6001",
                "YANDEX_API_KEY": "test-api-key",
                "YANDEX_FOLDER_ID": "folder-test",
                "YANDEX_MODEL_URI": "gpt://folder-test/yandexgpt/latest",
                "YANDEX_BASE_URL": "https://ai.api.cloud.yandex.net/v1",
                "YANDEX_TEMPERATURE": 0.1,
                "YANDEX_MAX_TOKENS": 6000,
                "YANDEX_TIMEOUT_SECONDS": 5,
            }
        )
        self.client = self.app.test_client()
        self.assertEqual(
            self.client.post("/api/session/role", json={"role": MANAGER}).status_code,
            200,
        )

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_endpoint_runs_model_response_through_workflow_and_saves_server_validation(self):
        with patch("ai_client.urlopen", return_value=_api_response(_model_result())) as mocked:
            response = self.client.post("/api/cases/RC-6001/analysis", json={})

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["model_result"]["route"], "MANUAL_REVIEW")
        self.assertEqual(payload["server_validation"]["effective_route"], "MANUAL_REVIEW")
        self.assertEqual(payload["server_validation"]["status"], "MANUAL_REVIEW_REQUIRED")
        self.assertTrue(mocked.called)
        with closing(connect_database(self.database_path)) as connection:
            run = connection.execute(
                """
                SELECT model_result_json, server_validation_json, status
                FROM analysis_runs WHERE run_id = ?
                """,
                (payload["run_id"],),
            ).fetchone()
            case = connection.execute(
                "SELECT status FROM cases WHERE case_id = 'RC-6001'"
            ).fetchone()
            self.assertEqual(run["status"], "MANUAL_REVIEW_REQUIRED")
            self.assertEqual(
                json.loads(run["server_validation_json"])["effective_route"],
                "MANUAL_REVIEW",
            )
            self.assertEqual(case["status"], "UNDER_MANUAL_REVIEW")
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM return_authorizations").fetchone()[0],
                0,
            )

    def test_invalid_compact_claims_fail_without_creating_a_result(self):
        invalid_responses = []

        unknown_route = _model_result()
        unknown_route["proposed_route"] = "APPROVE_NOW"
        invalid_responses.append(unknown_route)

        invalid_fact = _model_result()
        invalid_fact["fact_claims"] = [
            {
                "item_line_id": "1",
                "key": "invented_fact",
                "value": "YES",
                "excerpt_id": None,
            }
        ]
        invalid_responses.append(invalid_fact)

        invented_excerpt = _model_result()
        invented_excerpt["item_claims"] = [
            {
                "line_id": "1",
                "candidate_line_ids": [],
                "reason_code": "NOT_SUITABLE",
                "reason_detail": "Не подошёл",
                "reason_excerpt_id": "invented:EXCERPT",
                "relevance": "Позиция указана.",
            }
        ]
        invalid_responses.append(invented_excerpt)

        run_ids = []
        for compact_response in invalid_responses:
            with patch("ai_client.urlopen", return_value=_api_response(compact_response)):
                response = self.client.post("/api/cases/RC-6001/analysis", json={})
            self.assertEqual(response.status_code, 502)
            payload = response.get_json()
            self.assertEqual(payload["code"], "invalid_model_claims")
            run_ids.append(payload["run_id"])

        with closing(connect_database(self.database_path)) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM analysis_runs WHERE status = 'ERROR'"
                ).fetchone()[0],
                len(invalid_responses),
            )
            self.assertEqual(
                connection.execute(
                    "SELECT status FROM cases WHERE case_id = 'RC-6001'"
                ).fetchone()["status"],
                "OPEN",
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM return_authorizations").fetchone()[0],
                0,
            )
            audit_rows = connection.execute(
                """
                SELECT details_json FROM audit_log
                WHERE case_id = 'RC-6001' AND action = 'ANALYSIS_FAILED'
                """
            ).fetchall()
            diagnostics_by_run = {
                details["run_id"]: details.get("safe_diagnostic")
                for row in audit_rows
                for details in [json.loads(row["details_json"])]
            }
            for run_id in run_ids:
                self.assertIsNotNone(diagnostics_by_run[run_id])
            self.assertNotIn(
                "invented:EXCERPT",
                json.dumps(diagnostics_by_run, ensure_ascii=False),
            )

    def test_network_failure_audits_bounded_transport_metadata_without_mutating_case(self):
        with patch(
            "ai_client.urlopen",
            side_effect=URLError(ConnectionError("proxy secret")),
        ):
            response = self.client.post("/api/cases/RC-6001/analysis", json={})

        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.get_json()["code"], "provider_network_error")
        with closing(connect_database(self.database_path)) as connection:
            case = connection.execute(
                "SELECT status, context_version FROM cases WHERE case_id = 'RC-6001'"
            ).fetchone()
            audit = connection.execute(
                """
                SELECT details_json FROM audit_log
                WHERE case_id = 'RC-6001' AND action = 'ANALYSIS_FAILED'
                ORDER BY id DESC LIMIT 1
                """
            ).fetchone()
        details = json.loads(audit["details_json"])

        self.assertEqual(case["status"], "OPEN")
        self.assertEqual(case["context_version"], 1)
        self.assertEqual(details["safe_diagnostic"]["exception_class"], "URLError")
        self.assertEqual(details["safe_diagnostic"]["reason_type"], "ConnectionError")
        self.assertNotIn("proxy secret", audit["details_json"])

    def test_server_effective_route_is_independent_of_model_proposal(self):
        response_data = _model_result()
        response_data["proposed_route"] = "RECOMMEND_APPROVE"
        response_data["risk_claims"] = []

        with patch("ai_client.urlopen", return_value=_api_response(response_data)):
            response = self.client.post("/api/cases/RC-6001/analysis", json={})

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["model_result"]["route"], "RECOMMEND_APPROVE")
        self.assertEqual(
            payload["server_validation"]["effective_route"],
            "NEED_MORE_INFORMATION",
        )
        self.assertEqual(payload["server_validation"]["status"], "NEED_INFORMATION")
        comparison = next(
            check for check in payload["server_validation"]["checks"]
            if check["check"] == "ROUTE_COMPARISON"
        )
        self.assertEqual(comparison["result"], "DISAGREEMENT")
        self.assertTrue(payload["model_result"]["questions_for_customer"])
        self.assertNotIn(
            comparison["message"],
            payload["server_validation"]["blocking_reasons"],
        )
        with closing(connect_database(self.database_path)) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT status FROM cases WHERE case_id = 'RC-6001'"
                ).fetchone()["status"],
                "OPEN",
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM return_authorizations").fetchone()[0],
                0,
            )

    def test_provider_error_is_audited_without_fake_result_or_state_change(self):
        with patch("ai_client.urlopen", side_effect=TimeoutError()):
            response = self.client.post("/api/cases/RC-6001/analysis", json={})
        self.assertEqual(response.status_code, 504)
        self.assertEqual(response.get_json()["code"], "provider_timeout")
        with closing(connect_database(self.database_path)) as connection:
            run = connection.execute(
                """
                SELECT model_result_json, status, error
                FROM analysis_runs WHERE run_id = ?
                """,
                (response.get_json()["run_id"],),
            ).fetchone()
            self.assertEqual(run["status"], "ERROR")
            self.assertIsNone(run["model_result_json"])
            self.assertEqual(run["error"], "provider_timeout")
            self.assertEqual(
                connection.execute(
                    "SELECT status FROM cases WHERE case_id = 'RC-6001'"
                ).fetchone()["status"],
                "OPEN",
            )

    def test_context_changed_during_provider_call_cannot_save_or_apply_result(self):
        def mutate_context(*_args, **_kwargs):
            with closing(connect_database(self.database_path)) as connection:
                connection.execute(
                    "UPDATE cases SET context_version = context_version + 1 WHERE case_id = 'RC-6001'"
                )
                connection.commit()
            return _api_response(_model_result())

        with patch("ai_client.urlopen", side_effect=mutate_context):
            response = self.client.post("/api/cases/RC-6001/analysis", json={})

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()["error"], "stale_context")
        with closing(connect_database(self.database_path)) as connection:
            run = connection.execute(
                """
                SELECT model_result_json, server_validation_json, status, error
                FROM analysis_runs WHERE run_id = ?
                """,
                (response.get_json()["run_id"],),
            ).fetchone()
            self.assertEqual(run["status"], "ERROR")
            self.assertEqual(run["error"], "stale_context")
            self.assertIsNone(run["model_result_json"])
            self.assertIsNone(run["server_validation_json"])
            self.assertEqual(
                connection.execute(
                    "SELECT status FROM cases WHERE case_id = 'RC-6001'"
                ).fetchone()["status"],
                "OPEN",
            )

    def test_analysis_is_blocked_while_waiting_for_customer_information(self):
        with closing(connect_database(self.database_path)) as connection:
            connection.execute(
                "UPDATE cases SET status = 'AWAITING_INFORMATION' WHERE case_id = 'RC-6001'"
            )
            connection.commit()

        with patch("ai_client.urlopen") as mocked:
            response = self.client.post("/api/cases/RC-6001/analysis", json={})

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()["error"], "information_pending")
        mocked.assert_not_called()
        with closing(connect_database(self.database_path)) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM analysis_runs WHERE case_id = 'RC-6001'"
                ).fetchone()[0],
                0,
            )

    def _initial_message_id(self):
        with closing(connect_database(self.database_path)) as connection:
            row = connection.execute(
                """
                SELECT id FROM case_messages
                WHERE case_id = 'RC-6001' AND source = 'INITIAL_EMAIL'
                """
            ).fetchone()
        return str(row["id"])


if __name__ == "__main__":
    unittest.main()
