import copy
import json
import tempfile
import unittest
from pathlib import Path

from database import DATA_DIR, connect_database, import_initial_data
from workflow import (
    WorkflowError,
    add_customer_message,
    record_analysis_result,
    submit_decision,
)


FIXTURE_DIR = Path(__file__).parent / "fixtures"
EXPECTED_ROUTES_PATH = FIXTURE_DIR / "expected_routes.json"
MODEL_RECOMMENDATIONS_PATH = FIXTURE_DIR / "model_recommendations.json"
STATUS_BY_ROUTE = {
    "RECOMMEND_APPROVE": "RETURN_AUTHORIZED",
    "RECOMMEND_DENY": "RETURN_DENIED",
    "NEED_MORE_INFORMATION": "AWAITING_INFORMATION",
    "MANUAL_REVIEW": "UNDER_MANUAL_REVIEW",
    "DUPLICATE_OR_PROCESSED": "CLOSED_DUPLICATE",
}


def _read_fixture(path):
    with path.open(encoding="utf-8") as file:
        return json.load(file)


def _source(message_id, quote):
    if quote is None:
        return None
    return {
        "kind": "CUSTOMER_MESSAGE",
        "ref": str(message_id),
        "field": "body",
        "quote": quote,
    }


def _build_recommendation(connection, case_id, fixture):
    case = connection.execute(
        "SELECT order_number FROM cases WHERE case_id = ?", (case_id,)
    ).fetchone()
    message = connection.execute(
        """
        SELECT id FROM case_messages
        WHERE case_id = ? AND source = 'INITIAL_EMAIL'
        """,
        (case_id,),
    ).fetchone()
    if case is None or message is None:
        raise AssertionError(f"Missing imported case context for {case_id}.")

    order_items = {
        row["line_id"]: row
        for row in connection.execute(
            "SELECT line_id, sku FROM order_items WHERE order_number = ?",
            (case["order_number"],),
        )
    }
    items = []
    facts = []
    for item_fixture in fixture["items"]:
        line_id = item_fixture["line_id"]
        order_item = order_items.get(line_id)
        if order_item is None:
            raise AssertionError(f"Fixture {case_id} references unknown line {line_id}.")
        reason_code = item_fixture["reason_code"]
        reason_detail = item_fixture["reason_detail"]
        items.append(
            {
                "line_id": line_id,
                "candidate_line_ids": [],
                "sku": order_item["sku"],
                "reason_code": reason_code,
                "reason_detail": reason_detail,
                "reason_source": (
                    None
                    if reason_code == "UNKNOWN"
                    else _source(message["id"], item_fixture["reason_quote"])
                ),
                "relevance": item_fixture.get(
                    "relevance", "Клиент описывает товар и причину обращения."
                ),
            }
        )
        for key, fact_fixture in item_fixture["facts"].items():
            facts.append(
                {
                    "item_line_id": line_id,
                    "key": key,
                    "value": fact_fixture["value"],
                    "source": _source(message["id"], fact_fixture.get("quote")),
                }
            )

    missing = [
        {
            "item_line_id": entry["line_id"],
            "field": entry["field"],
            "why": entry["why"],
            "rule_ids": entry["rule_ids"],
        }
        for entry in fixture["missing"]
    ]
    questions = [entry["question"] for entry in fixture["missing"]]
    rules = [
        {
            "rule_id": rule_id,
            "fact_keys": list(dict.fromkeys(fact["key"] for fact in facts)),
            "rationale": f"Применение {rule_id} подтверждается указанными сведениями.",
        }
        for rule_id in fixture["rules"]
    ]
    history = [
        {
            "record_id": candidate["record_id"],
            "item_line_id": candidate["line_id"],
            "item_match": candidate["item_match"],
            "reason_code": candidate["reason_code"],
            "basis_match": candidate["basis_match"],
            "evidence_fact_keys": candidate["evidence_fact_keys"],
        }
        for candidate in fixture["history"]
    ]
    risks = [
        {
            "type": risk["type"],
            "description": risk["description"],
            "item_line_id": risk["line_id"],
            "fact_keys": risk["fact_keys"],
        }
        for risk in fixture["risks"]
    ]
    return {
        "model_result": {
            "case_id": case_id,
            "items": items,
            "facts": facts,
            "route": fixture["route"],
            "applied_rules": rules,
            "history_analysis": {
                "checked": True,
                "candidates": history,
                "conclusion": fixture["history_conclusion"],
            },
            "missing_information": missing,
            "questions_for_customer": questions,
            "risks": risks,
            "route_rationale": "Тестовая рекомендация составлена из исходного письма, заказа, истории и политики.",
            "customer_draft": (
                "Уточните, пожалуйста:\n" + "\n".join(questions)
                if questions
                else "Обращение принято к рассмотрению менеджером."
            ),
            "manager_note": "Тестовый менеджерский контекст: проверить процитированные факты и основание.",
        }
    }


class SeedRouteIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "seed-routes.sqlite3"
        import_initial_data(self.database_path, DATA_DIR)
        self.connection = connect_database(self.database_path)
        self.expected = _read_fixture(EXPECTED_ROUTES_PATH)
        self.recommendations = _read_fixture(MODEL_RECOMMENDATIONS_PATH)

    def tearDown(self):
        self.connection.close()
        self.temp_dir.cleanup()

    def test_all_seed_cases_match_expected_routes_through_validator_and_workflow(self):
        self.assertEqual(set(self.recommendations), set(self.expected))
        self.assertEqual(len(self.expected), 16)
        mismatches = []

        for case_id in sorted(self.expected):
            with self.subTest(case_id=case_id):
                initial = self.connection.execute(
                    "SELECT context_version, status FROM cases WHERE case_id = ?",
                    (case_id,),
                ).fetchone()
                self.assertIsNotNone(initial)
                recommendation = _build_recommendation(
                    self.connection, case_id, self.recommendations[case_id]
                )
                recorded = record_analysis_result(
                    self.connection,
                    case_id=case_id,
                    context_version=initial["context_version"],
                    model_response=recommendation,
                    actor="TEST",
                    created_at="2026-12-09T10:00:00+00:00",
                )
                validation = recorded["server_validation"]
                expected_route = self.expected[case_id]
                if validation["effective_route"] != expected_route:
                    mismatches.append(
                        {
                            "case_id": case_id,
                            "expected": expected_route,
                            "proposed": recommendation["model_result"]["route"],
                            "effective": validation["effective_route"],
                            "validation_status": validation["status"],
                            "blocking_reasons": validation["blocking_reasons"],
                        }
                    )
                    with self.assertRaises(WorkflowError):
                        submit_decision(
                            self.connection,
                            case_id=case_id,
                            analysis_run_id=recorded["run_id"],
                            selected_route=expected_route,
                            reason="Попытка принять отклонённую рекомендацию.",
                        )
                    current = self.connection.execute(
                        "SELECT status FROM cases WHERE case_id = ?", (case_id,)
                    ).fetchone()
                    safe_status = (
                        "UNDER_MANUAL_REVIEW"
                        if validation["effective_route"] == "MANUAL_REVIEW"
                        else initial["status"]
                    )
                    self.assertEqual(current["status"], safe_status)
                    self.assertEqual(
                        self.connection.execute(
                            "SELECT COUNT(*) FROM return_authorizations WHERE case_id = ?",
                            (case_id,),
                        ).fetchone()[0],
                        0,
                    )
                    continue

                if expected_route == "MANUAL_REVIEW":
                    expected_validation_status = "MANUAL_REVIEW_REQUIRED"
                elif expected_route == "NEED_MORE_INFORMATION":
                    expected_validation_status = "NEED_INFORMATION"
                else:
                    expected_validation_status = "PASS"
                self.assertEqual(validation["status"], expected_validation_status)

                if expected_route == "MANUAL_REVIEW":
                    expected_case_status = "UNDER_MANUAL_REVIEW"
                    final_case_status = expected_case_status
                    authorization_id = None
                else:
                    decision = submit_decision(
                        self.connection,
                        case_id=case_id,
                        analysis_run_id=recorded["run_id"],
                        selected_route=expected_route,
                    )
                    expected_case_status = STATUS_BY_ROUTE[expected_route]
                    final_case_status = expected_case_status
                    authorization_id = decision["authorization_id"]
                    current_after_decision = self.connection.execute(
                        "SELECT status FROM cases WHERE case_id = ?", (case_id,)
                    ).fetchone()
                    self.assertEqual(
                        current_after_decision["status"],
                        expected_case_status,
                    )

                    if expected_route == "NEED_MORE_INFORMATION":
                        reply = add_customer_message(
                            self.connection,
                            case_id=case_id,
                            body="Ответ на опубликованный тестовый вопрос.",
                        )
                        self.assertEqual(reply["status"], "OPEN")
                        self.assertEqual(reply["context_version"], initial["context_version"] + 1)
                        final_case_status = "OPEN"
                        reopened = self.connection.execute(
                            "SELECT status FROM cases WHERE case_id = ?", (case_id,)
                        ).fetchone()
                        self.assertEqual(reopened["status"], "OPEN")

                current = self.connection.execute(
                    "SELECT status FROM cases WHERE case_id = ?", (case_id,)
                ).fetchone()
                self.assertEqual(current["status"], final_case_status)
                authorization_count = self.connection.execute(
                    "SELECT COUNT(*) FROM return_authorizations WHERE case_id = ?",
                    (case_id,),
                ).fetchone()[0]
                if expected_route == "RECOMMEND_APPROVE":
                    self.assertIsNotNone(authorization_id)
                    self.assertEqual(authorization_count, 1)
                else:
                    self.assertIsNone(authorization_id)
                    self.assertEqual(authorization_count, 0)

        self.assertEqual(mismatches, [], msg=json.dumps(mismatches, ensure_ascii=False))

    def test_wrong_model_route_cannot_bypass_server_validation_or_human_gate(self):
        case_id = "RC-6009"
        case = self.connection.execute(
            "SELECT context_version FROM cases WHERE case_id = ?", (case_id,)
        ).fetchone()
        recommendation = _build_recommendation(
            self.connection, case_id, self.recommendations[case_id]
        )
        untrusted = copy.deepcopy(recommendation)
        untrusted["model_result"]["route"] = "RECOMMEND_APPROVE"

        recorded = record_analysis_result(
            self.connection,
            case_id=case_id,
            context_version=case["context_version"],
            model_response=untrusted,
            actor="TEST",
            created_at="2026-12-09T10:01:00+00:00",
        )
        self.assertEqual(
            recorded["server_validation"]["effective_route"],
            self.expected[case_id],
        )
        expected_status = {
            "NEED_MORE_INFORMATION": "NEED_INFORMATION",
            "MANUAL_REVIEW": "MANUAL_REVIEW_REQUIRED",
        }.get(self.expected[case_id], "PASS")
        self.assertEqual(recorded["server_validation"]["status"], expected_status)
        comparison = next(
            check for check in recorded["server_validation"]["checks"]
            if check["check"] == "ROUTE_COMPARISON"
        )
        self.assertEqual(comparison["result"], "DISAGREEMENT")
        with self.assertRaises(WorkflowError):
            submit_decision(
                self.connection,
                case_id=case_id,
                analysis_run_id=recorded["run_id"],
                selected_route="RECOMMEND_APPROVE",
                reason="Недопустимая попытка обойти проверку.",
            )
        expected_case_status = {
            "NEED_MORE_INFORMATION": "OPEN",
            "MANUAL_REVIEW": "UNDER_MANUAL_REVIEW",
        }.get(self.expected[case_id], "AWAITING_DECISION")
        self.assertEqual(
            self.connection.execute(
                "SELECT status FROM cases WHERE case_id = ?", (case_id,)
            ).fetchone()["status"],
            expected_case_status,
        )
        self.assertEqual(
            self.connection.execute(
                "SELECT COUNT(*) FROM return_authorizations WHERE case_id = ?",
                (case_id,),
            ).fetchone()[0],
            0,
        )


if __name__ == "__main__":
    unittest.main()
