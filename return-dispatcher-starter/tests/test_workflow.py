import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from app import CUSTOMER, MANAGER, create_app
from database import DATA_DIR, connect_database, import_initial_data
from workflow import (
    WorkflowError,
    add_customer_message,
    correct_fact,
    record_analysis_error,
    record_analysis_result,
    submit_decision,
)


class WorkflowIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "workflow.sqlite3"
        import_initial_data(self.database_path, DATA_DIR)
        self.connection = connect_database(self.database_path)
        self.case_id = "CASE-WORKFLOW"
        self.order_number = "ORDER-WORKFLOW"
        self.connection.execute(
            """
            INSERT INTO orders
                (order_number, customer_name, created_at, delivered_at, status, delivery_city)
            VALUES (?, 'Example customer', '2026-01-01', '2026-01-01', 'DELIVERED', 'City')
            """,
            (self.order_number,),
        )
        self.connection.execute(
            """
            INSERT INTO order_items
                (order_number, line_id, sku, name, category, quantity, price_rub)
            VALUES (?, '1', 'SKU-1', 'Example item', 'APPAREL', 1, 12000)
            """,
            (self.order_number,),
        )
        self.connection.execute(
            """
            INSERT INTO cases
                (case_id, status, opened_at, channel, sender_name, order_number, subject)
            VALUES (?, 'OPEN', '2026-01-15', 'EMAIL', 'Example customer', ?, 'Example request')
            """,
            (self.case_id, self.order_number),
        )
        self.connection.execute(
            """
            INSERT INTO case_messages
                (case_id, author_role, body, created_at, source)
            VALUES (?, 'CUSTOMER', ?, '2026-01-15', 'INITIAL_EMAIL')
            """,
            (self.case_id, "Не подошёл товар; хочу вернуть. Ярлыки на месте."),
        )
        self.connection.commit()
        self.message_id = str(
            self.connection.execute(
                "SELECT id FROM case_messages WHERE case_id = ? AND source = 'INITIAL_EMAIL'",
                (self.case_id,),
            ).fetchone()["id"]
        )

    def tearDown(self):
        self.connection.close()
        self.temp_dir.cleanup()

    def model_response(
        self,
        route="RECOMMEND_APPROVE",
        *,
        category="APPAREL",
        set_complete="YES",
        worn="NO",
        tags="YES",
        include_questions=False,
        risk=None,
    ):
        body = "Не подошёл товар; хочу вернуть. Ярлыки на месте."
        self.connection.execute(
            "UPDATE case_messages SET body = ? WHERE case_id = ?",
            (body, self.case_id),
        )
        self.connection.commit()
        category_values = {
            "APPAREL": (
                ("condition_description", "Товар осмотрен, видимых повреждений нет"),
                ("worn_outside_tryon", worn),
                ("tags_on_item", tags),
                ("set_complete", set_complete),
            ),
            "HIGH_VALUE_ELECTRONICS": (
                ("condition_description", "Товар осмотрен, видимых повреждений нет"),
                ("item_damaged", "NO"),
                ("turned_on_after_delivery", "YES"),
            ),
        }
        facts = []
        for key, value in category_values[category]:
            quote = "Ярлыки на месте." if key == "tags_on_item" else "Не подошёл товар; хочу вернуть."
            facts.append(
                {
                    "item_line_id": "1",
                    "key": key,
                    "value": value,
                    "source": (
                        None
                        if value == "UNKNOWN"
                        else {
                            "kind": "CUSTOMER_MESSAGE",
                            "ref": self.message_id,
                            "field": "body",
                            "quote": quote,
                        }
                    ),
                }
            )
        missing = []
        questions = []
        if include_questions:
            missing = [
                {
                    "item_line_id": "1",
                    "field": "set_complete",
                    "why": "Нужно уточнить комплект.",
                    "rule_ids": ["P-2", "C-1"],
                }
            ]
            questions = ["Сохранены ли все части комплекта?"]
        rules = [
            {
                "rule_id": "P-2",
                "fact_keys": [fact["key"] for fact in facts],
                "rationale": "Проверка достаточности сведений.",
            },
            {
                "rule_id": "C-1" if category == "APPAREL" else "C-4",
                "fact_keys": [fact["key"] for fact in facts],
                "rationale": "Проверены условия товарной категории.",
            },
        ]
        if category == "APPAREL":
            rules.insert(
                0,
                {"rule_id": "P-1", "fact_keys": [], "rationale": "Срок рассчитывается сервером."},
            )
        return {
            "model_result": {
                "case_id": self.case_id,
                "items": [
                    {
                        "line_id": "1",
                        "candidate_line_ids": [],
                        "sku": "SKU-1",
                        "reason_code": "NOT_SUITABLE",
                        "reason_detail": "Не подошёл товар",
                        "reason_source": {
                            "kind": "CUSTOMER_MESSAGE",
                            "ref": self.message_id,
                            "field": "body",
                            "quote": "Не подошёл товар; хочу вернуть.",
                        },
                        "relevance": "Позиция указана в обращении.",
                    }
                ],
                "facts": facts,
                "route": route,
                "applied_rules": rules,
                "history_analysis": {
                    "checked": True,
                    "candidates": [],
                    "conclusion": "NONE_FOUND",
                },
                "missing_information": missing,
                "questions_for_customer": questions,
                "risks": [risk] if risk else [],
                "route_rationale": "Тестовый структурированный результат.",
                "customer_draft": (
                    "Уточните, пожалуйста, сохранён ли полный комплект?"
                    if include_questions
                    else "Обращение принято и будет рассмотрено менеджером."
                ),
                "manager_note": "Тестовая внутренняя заметка.",
            }
        }

    def record(self, model=None):
        return record_analysis_result(
            self.connection,
            case_id=self.case_id,
            context_version=1,
            model_response=model or self.model_response(),
            created_at="2026-01-15T12:00:00+00:00",
        )

    def test_manager_approval_is_atomic_and_creates_one_authorization(self):
        result = self.record()
        self.assertEqual(result["server_validation"]["status"], "PASS")
        self.assertEqual(
            self.connection.execute(
                "SELECT status FROM cases WHERE case_id = ?", (self.case_id,)
            ).fetchone()["status"],
            "AWAITING_DECISION",
        )
        decision = submit_decision(
            self.connection,
            case_id=self.case_id,
            analysis_run_id=result["run_id"],
            selected_route="RECOMMEND_APPROVE",
        )
        self.assertEqual(decision["status"], "RETURN_AUTHORIZED")
        self.assertEqual(
            self.connection.execute(
                "SELECT COUNT(*) FROM return_authorizations WHERE case_id = ?",
                (self.case_id,),
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.connection.execute(
                "SELECT COUNT(*) FROM return_authorization_items WHERE authorization_id = ?",
                (decision["authorization_id"],),
            ).fetchone()[0],
            1,
        )
        with self.assertRaises(WorkflowError):
            submit_decision(
                self.connection,
                case_id=self.case_id,
                analysis_run_id=result["run_id"],
                selected_route="RECOMMEND_APPROVE",
            )
        self.assertEqual(
            self.connection.execute(
                "SELECT COUNT(*) FROM return_authorizations WHERE case_id = ?",
                (self.case_id,),
            ).fetchone()[0],
            1,
        )

    def test_model_information_route_disagreement_uses_server_approval_and_audits_it(self):
        result = self.record(self.model_response(route="NEED_MORE_INFORMATION"))
        validation = result["server_validation"]
        self.assertEqual(validation["status"], "PASS")
        self.assertEqual(validation["effective_route"], "RECOMMEND_APPROVE")
        comparison = next(
            check for check in validation["checks"]
            if check["check"] == "ROUTE_COMPARISON"
        )
        self.assertEqual(comparison["result"], "DISAGREEMENT")
        self.assertEqual(
            self.connection.execute(
                "SELECT COUNT(*) FROM return_authorizations WHERE case_id = ?",
                (self.case_id,),
            ).fetchone()[0],
            0,
        )
        audit = self.connection.execute(
            """
            SELECT details_json FROM audit_log
            WHERE case_id = ? AND action = 'ANALYSIS_COMPLETED'
            ORDER BY id DESC LIMIT 1
            """,
            (self.case_id,),
        ).fetchone()
        self.assertEqual(
            json.loads(audit["details_json"])["route_comparison"]["result"],
            "DISAGREEMENT",
        )
        with self.assertRaises(WorkflowError):
            submit_decision(
                self.connection,
                case_id=self.case_id,
                analysis_run_id=result["run_id"],
                selected_route="RECOMMEND_APPROVE",
            )
        decision = submit_decision(
            self.connection,
            case_id=self.case_id,
            analysis_run_id=result["run_id"],
            selected_route="RECOMMEND_APPROVE",
            reason="Подтверждаю серверную рекомендацию после проверки.",
        )
        self.assertEqual(decision["status"], "RETURN_AUTHORIZED")

    def test_analysis_failure_audit_keeps_only_allowlisted_claim_diagnostic(self):
        run_id = record_analysis_error(
            self.connection,
            self.case_id,
            error_code="invalid_model_claims",
            diagnostic={
                "field": "response",
                "violation": "field_set_mismatch",
                "expected": ["proposed_route", "item_claims"],
                "actual": {
                    "missing_fields": ["item_claims"],
                    "unexpected_field_count": 1,
                },
            },
        )
        audit = self.connection.execute(
            """
            SELECT details_json FROM audit_log
            WHERE case_id = ? AND action = 'ANALYSIS_FAILED'
            ORDER BY id DESC LIMIT 1
            """,
            (self.case_id,),
        ).fetchone()
        details = json.loads(audit["details_json"])

        self.assertEqual(details["safe_diagnostic"]["field"], "response")
        self.assertEqual(
            details["safe_diagnostic"]["actual"],
            {"missing_fields": ["item_claims"], "unexpected_field_count": 1},
        )
        self.assertIsNone(
            self.connection.execute(
                "SELECT model_result_json FROM analysis_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()["model_result_json"]
        )
        unsafe_run_id = record_analysis_error(
            self.connection,
            self.case_id,
            error_code="invalid_model_claims",
            diagnostic={
                "field": "response",
                "violation": "wrong_type",
                "expected": "object",
                "actual": {"type": "string", "message": "customer@example.invalid"},
            },
        )
        unsafe_audit = self.connection.execute(
            "SELECT details_json FROM audit_log WHERE action = 'ANALYSIS_FAILED' "
            "AND case_id = ? ORDER BY id DESC LIMIT 1",
            (self.case_id,),
        ).fetchone()
        self.assertNotIn("safe_diagnostic", json.loads(unsafe_audit["details_json"]))
        self.assertNotIn(
            "customer@example.invalid",
            unsafe_audit["details_json"],
        )
        self.assertIsNone(
            self.connection.execute(
                "SELECT model_result_json FROM analysis_runs WHERE run_id = ?",
                (unsafe_run_id,),
            ).fetchone()["model_result_json"]
        )

    def test_transport_diagnostic_audit_excludes_free_text(self):
        record_analysis_error(
            self.connection,
            self.case_id,
            error_code="provider_network_error",
            diagnostic={
                "exception_class": "URLError",
                "stage": "request",
                "reason_type": "ConnectionError",
                "errno": 10061,
                "duration_ms": 37,
                "message": "proxy secret https://internal.invalid",
            },
        )
        audit = self.connection.execute(
            """
            SELECT details_json FROM audit_log
            WHERE case_id = ? AND action = 'ANALYSIS_FAILED'
            ORDER BY id DESC LIMIT 1
            """,
            (self.case_id,),
        ).fetchone()

        self.assertNotIn("safe_diagnostic", json.loads(audit["details_json"]))
        self.assertNotIn("proxy secret", audit["details_json"])

    def test_analysis_audit_preserves_rejected_risk_and_applicability_warning(self):
        risk = {
            "type": "HIGH_VALUE",
            "description": "Model risk claim.",
            "item_line_id": "1",
            "fact_keys": [],
        }
        result = self.record(self.model_response(risk=risk))
        audit = self.connection.execute(
            """
            SELECT details_json FROM audit_log
            WHERE case_id = ? AND action = 'ANALYSIS_COMPLETED'
            ORDER BY id DESC LIMIT 1
            """,
            (self.case_id,),
        ).fetchone()
        details = json.loads(audit["details_json"])

        self.assertEqual(result["model_result"]["risks"], [risk])
        self.assertEqual(result["server_validation"]["effective_route"], "RECOMMEND_APPROVE")
        self.assertEqual(details["risk_applicability"]["result"], "WARNING")
        stored = self.connection.execute(
            "SELECT model_result_json FROM analysis_runs WHERE run_id = ?",
            (result["run_id"],),
        ).fetchone()
        self.assertEqual(
            json.loads(stored["model_result_json"])["model_result"]["risks"],
            [risk],
        )
        self.assertEqual(
            self.connection.execute(
                "SELECT COUNT(*) FROM return_authorizations WHERE case_id = ?",
                (self.case_id,),
            ).fetchone()[0],
            0,
        )

    def test_model_approval_disagreement_with_server_denial_cannot_authorize(self):
        result = self.record(
            self.model_response(route="RECOMMEND_APPROVE", worn="YES")
        )
        self.assertEqual(result["server_validation"]["status"], "PASS")
        self.assertEqual(result["server_validation"]["effective_route"], "RECOMMEND_DENY")
        comparison = next(
            check for check in result["server_validation"]["checks"]
            if check["check"] == "ROUTE_COMPARISON"
        )
        self.assertEqual(comparison["result"], "DISAGREEMENT")
        self.assertEqual(
            self.connection.execute(
                "SELECT COUNT(*) FROM return_authorizations WHERE case_id = ?",
                (self.case_id,),
            ).fetchone()[0],
            0,
        )
        with self.assertRaises(WorkflowError):
            submit_decision(
                self.connection,
                case_id=self.case_id,
                analysis_run_id=result["run_id"],
                selected_route="RECOMMEND_APPROVE",
                reason="Проба запрещённого маршрута.",
            )
        decision = submit_decision(
            self.connection,
            case_id=self.case_id,
            analysis_run_id=result["run_id"],
            selected_route="RECOMMEND_DENY",
            reason="Подтверждаю установленное сервером несоответствие.",
        )
        self.assertEqual(decision["status"], "RETURN_DENIED")
        self.assertEqual(
            self.connection.execute(
                "SELECT COUNT(*) FROM return_authorizations WHERE case_id = ?",
                (self.case_id,),
            ).fetchone()[0],
            0,
        )

    def test_model_approval_disagreement_with_server_information_route_builds_questions(self):
        result = self.record(
            self.model_response(
                route="RECOMMEND_APPROVE",
                set_complete="UNKNOWN",
                include_questions=True,
            )
        )
        self.assertEqual(result["server_validation"]["status"], "NEED_INFORMATION")
        self.assertEqual(
            result["server_validation"]["effective_route"],
            "NEED_MORE_INFORMATION",
        )
        questions = result["model_result"]["questions_for_customer"]
        self.assertEqual(questions, ["Сохранена ли комплектность товара?"])
        self.assertEqual(
            self.connection.execute(
                "SELECT COUNT(*) FROM return_authorizations WHERE case_id = ?",
                (self.case_id,),
            ).fetchone()[0],
            0,
        )
        decision = submit_decision(
            self.connection,
            case_id=self.case_id,
            analysis_run_id=result["run_id"],
            selected_route="NEED_MORE_INFORMATION",
            reason="Следую серверной рекомендации запросить недостающий факт.",
        )
        self.assertEqual(decision["status"], "AWAITING_INFORMATION")
        self.assertEqual(
            self.connection.execute(
                "SELECT COUNT(*) FROM return_authorizations WHERE case_id = ?",
                (self.case_id,),
            ).fetchone()[0],
            0,
        )

    def test_model_approval_disagreement_with_server_manual_review_stays_gated(self):
        self.connection.execute(
            """
            UPDATE order_items
            SET category = 'HIGH_VALUE_ELECTRONICS', price_rub = 30000
            WHERE order_number = ? AND line_id = '1'
            """,
            (self.order_number,),
        )
        self.connection.commit()
        result = self.record(
            self.model_response(
                route="RECOMMEND_APPROVE",
                category="HIGH_VALUE_ELECTRONICS",
            )
        )
        self.assertEqual(
            result["server_validation"]["status"],
            "MANUAL_REVIEW_REQUIRED",
        )
        self.assertEqual(result["server_validation"]["effective_route"], "MANUAL_REVIEW")
        comparison = next(
            check for check in result["server_validation"]["checks"]
            if check["check"] == "ROUTE_COMPARISON"
        )
        self.assertEqual(comparison["result"], "DISAGREEMENT")
        self.assertEqual(
            self.connection.execute(
                "SELECT status FROM cases WHERE case_id = ?",
                (self.case_id,),
            ).fetchone()["status"],
            "UNDER_MANUAL_REVIEW",
        )
        self.assertEqual(
            self.connection.execute(
                "SELECT COUNT(*) FROM return_authorizations WHERE case_id = ?",
                (self.case_id,),
            ).fetchone()[0],
            0,
        )
        with self.assertRaises(WorkflowError):
            submit_decision(
                self.connection,
                case_id=self.case_id,
                analysis_run_id=result["run_id"],
                selected_route="RECOMMEND_APPROVE",
            )
        self.assertEqual(
            self.connection.execute(
                "SELECT COUNT(*) FROM return_authorizations WHERE case_id = ?",
                (self.case_id,),
            ).fetchone()[0],
            0,
        )
        with self.assertRaises(WorkflowError):
            submit_decision(
                self.connection,
                case_id=self.case_id,
                analysis_run_id=result["run_id"],
                selected_route="RECOMMEND_APPROVE",
                reason="Недопустимо обойти серверное ручное рассмотрение.",
            )
        self.assertEqual(
            self.connection.execute(
                "SELECT COUNT(*) FROM return_authorizations WHERE case_id = ?",
                (self.case_id,),
            ).fetchone()[0],
            0,
        )

    def test_manager_may_change_route_only_with_reason_and_server_rechecks(self):
        result = self.record()
        with self.assertRaises(WorkflowError) as missing_reason:
            submit_decision(
                self.connection,
                case_id=self.case_id,
                analysis_run_id=result["run_id"],
                selected_route="RECOMMEND_DENY",
            )
        self.assertEqual(missing_reason.exception.code, "reason_required")
        with self.assertRaises(WorkflowError) as blocked:
            submit_decision(
                self.connection,
                case_id=self.case_id,
                analysis_run_id=result["run_id"],
                selected_route="RECOMMEND_DENY",
                reason="Менеджер просит отказать.",
            )
        self.assertEqual(blocked.exception.code, "route_not_allowed")
        self.assertEqual(
            self.connection.execute(
                "SELECT COUNT(*) FROM manager_decisions WHERE case_id = ?",
                (self.case_id,),
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.connection.execute(
                "SELECT status FROM cases WHERE case_id = ?", (self.case_id,)
            ).fetchone()["status"],
            "AWAITING_DECISION",
        )

    def test_manager_can_route_to_manual_review_with_reason(self):
        result = self.record()
        decision = submit_decision(
            self.connection,
            case_id=self.case_id,
            analysis_run_id=result["run_id"],
            selected_route="MANUAL_REVIEW",
            reason="Нужна дополнительная ручная оценка.",
        )
        self.assertEqual(decision["status"], "UNDER_MANUAL_REVIEW")
        self.assertIsNone(decision["authorization_id"])

    def test_supported_denial_is_confirmed_without_authorization(self):
        model = self.model_response(route="RECOMMEND_DENY", worn="YES")
        result = self.record(model)
        self.assertEqual(result["server_validation"]["status"], "PASS")
        decision = submit_decision(
            self.connection,
            case_id=self.case_id,
            analysis_run_id=result["run_id"],
            selected_route="RECOMMEND_DENY",
        )
        self.assertEqual(decision["status"], "RETURN_DENIED")
        self.assertEqual(
            self.connection.execute("SELECT COUNT(*) FROM return_authorizations").fetchone()[0],
            0,
        )

    def test_request_information_publishes_questions_and_client_reply_stales_analysis(self):
        model = self.model_response(
            route="NEED_MORE_INFORMATION",
            set_complete="UNKNOWN",
            include_questions=True,
        )
        result = self.record(model)
        self.assertEqual(result["server_validation"]["status"], "NEED_INFORMATION")
        decision = submit_decision(
            self.connection,
            case_id=self.case_id,
            analysis_run_id=result["run_id"],
            selected_route="NEED_MORE_INFORMATION",
        )
        self.assertEqual(decision["status"], "AWAITING_INFORMATION")
        answer = add_customer_message(
            self.connection,
            case_id=self.case_id,
            body="Да, все части комплекта сохранены.",
        )
        self.assertEqual(answer["context_version"], 2)
        self.assertEqual(answer["status"], "OPEN")
        run = self.connection.execute(
            "SELECT status FROM analysis_runs WHERE run_id = ?", (result["run_id"],)
        ).fetchone()
        self.assertEqual(run["status"], "STALE_CONTEXT")
        old_validation = result["server_validation"]
        self.assertEqual(old_validation["analyzed_context_version"], 1)

    def test_mandatory_manual_review_does_not_create_authorization(self):
        model = self.model_response(
            route="MANUAL_REVIEW",
            risk={
                "type": "CONFLICTING_FACTS",
                "description": "Для теста требуется ручное рассмотрение.",
                "item_line_id": "1",
                "fact_keys": ["set_complete"],
            },
        )
        result = self.record(model)
        self.assertEqual(result["server_validation"]["status"], "MANUAL_REVIEW_REQUIRED")
        self.assertEqual(
            self.connection.execute(
                "SELECT status FROM cases WHERE case_id = ?", (self.case_id,)
            ).fetchone()["status"],
            "UNDER_MANUAL_REVIEW",
        )
        self.assertEqual(
            self.connection.execute("SELECT COUNT(*) FROM return_authorizations").fetchone()[0],
            0,
        )

    def test_cannot_bypass_manual_review_or_reopen_terminal_case(self):
        self.connection.execute(
            "UPDATE order_items SET category = 'HIGH_VALUE_ELECTRONICS', price_rub = 30000 "
            "WHERE order_number = ? AND line_id = '1'",
            (self.order_number,),
        )
        self.connection.execute(
            "UPDATE order_items SET category = 'HIGH_VALUE_ELECTRONICS', price_rub = 30000 "
            "WHERE order_number = ? AND line_id = '1'",
            (self.order_number,),
        )
        self.connection.commit()
        model = self.model_response(category="HIGH_VALUE_ELECTRONICS")
        result = self.record(model)
        self.assertEqual(result["server_validation"]["effective_route"], "MANUAL_REVIEW")
        self.assertEqual(result["server_validation"]["status"], "MANUAL_REVIEW_REQUIRED")
        self.assertEqual(
            self.connection.execute(
                "SELECT status FROM cases WHERE case_id = ?", (self.case_id,)
            ).fetchone()["status"],
            "UNDER_MANUAL_REVIEW",
        )
        with self.assertRaises(WorkflowError):
            submit_decision(
                self.connection,
                case_id=self.case_id,
                analysis_run_id=result["run_id"],
                selected_route="RECOMMEND_APPROVE",
                reason="Обойти ручное рассмотрение.",
            )

        self.connection.execute(
            "UPDATE cases SET status = 'RETURN_DENIED' WHERE case_id = ?", (self.case_id,)
        )
        self.connection.commit()
        with self.assertRaises(WorkflowError):
            record_analysis_result(
                self.connection,
                case_id=self.case_id,
                context_version=1,
                model_response=model,
            )

    def test_duplicate_route_wins_and_closes_without_new_authorization(self):
        self.connection.execute(
            """
            INSERT INTO return_history
                (record_id, order_number, item_line_id, reason_code, reason_detail,
                 status, authorization_reference, opened_at, closed_at)
            VALUES ('H-EXACT', ?, '1', 'NOT_SUITABLE', 'Не подошёл товар',
                    'RETURN_AUTHORIZED', 'AUTH-OLD', '2026-01-05', '2026-01-06')
            """,
            (self.order_number,),
        )
        self.connection.commit()
        result = self.record(self.model_response(route="DUPLICATE_OR_PROCESSED"))
        self.assertEqual(result["server_validation"]["effective_route"], "DUPLICATE_OR_PROCESSED")
        decision = submit_decision(
            self.connection,
            case_id=self.case_id,
            analysis_run_id=result["run_id"],
            selected_route="DUPLICATE_OR_PROCESSED",
        )
        self.assertEqual(decision["status"], "CLOSED_DUPLICATE")
        self.assertIsNone(decision["authorization_id"])

    def test_fact_correction_versions_context_and_blocks_old_run(self):
        result = self.record()
        changed = correct_fact(
            self.connection,
            case_id=self.case_id,
            item_line_id="1",
            fact_key="worn_outside_tryon",
            value="YES",
            reason="Менеджер исправил интерпретацию.",
        )
        self.assertEqual(changed["context_version"], 2)
        with self.assertRaises(WorkflowError):
            submit_decision(
                self.connection,
                case_id=self.case_id,
                analysis_run_id=result["run_id"],
                selected_route="RECOMMEND_APPROVE",
            )
        self.assertEqual(
            self.connection.execute(
                "SELECT COUNT(*) FROM case_fact_history WHERE case_id = ?",
                (self.case_id,),
            ).fetchone()[0],
            1,
        )

    def test_invalid_confirmation_rolls_back_everything(self):
        result = self.record()
        self.connection.execute(
            """
            CREATE TRIGGER fail_authorization_insert
            BEFORE INSERT ON return_authorizations
            BEGIN
                SELECT RAISE(ABORT, 'simulated authorization failure');
            END
            """
        )
        self.connection.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            submit_decision(
                self.connection,
                case_id=self.case_id,
                analysis_run_id=result["run_id"],
                selected_route="RECOMMEND_APPROVE",
            )
        self.assertEqual(
            self.connection.execute(
                "SELECT status FROM cases WHERE case_id = ?", (self.case_id,)
            ).fetchone()["status"],
            "AWAITING_DECISION",
        )
        self.assertEqual(
            self.connection.execute("SELECT COUNT(*) FROM manager_decisions").fetchone()[0],
            0,
        )
        self.assertEqual(
            self.connection.execute("SELECT COUNT(*) FROM return_authorizations").fetchone()[0],
            0,
        )

    def test_all_seed_cases_accept_isolated_conservative_recommendations(self):
        with closing(connect_database(self.database_path)) as seeded:
            case_ids = [
                row["case_id"]
                for row in seeded.execute("SELECT case_id FROM cases ORDER BY case_id")
                if row["case_id"].startswith("RC-")
            ]
            self.assertEqual(len(case_ids), 16)
            for case_id in case_ids:
                context_version = seeded.execute(
                    "SELECT context_version FROM cases WHERE case_id = ?", (case_id,)
                ).fetchone()["context_version"]
                response = {
                    "model_result": {
                        "case_id": case_id,
                        "items": [],
                        "facts": [],
                        "route": "MANUAL_REVIEW",
                        "applied_rules": [],
                        "history_analysis": {
                            "checked": True,
                            "candidates": [],
                            "conclusion": "UNCERTAIN",
                        },
                        "missing_information": [],
                        "questions_for_customer": [],
                        "risks": [
                            {
                                "type": "OTHER",
                                "description": "Изолированный безопасный integration-test input.",
                                "item_line_id": None,
                                "fact_keys": [],
                            }
                        ],
                        "route_rationale": "Тестовый результат не является эталонным маршрутом.",
                        "customer_draft": "Обращение принято к проверке менеджером.",
                        "manager_note": "Тестовый ручной разбор.",
                    }
                }
                recorded = record_analysis_result(
                    seeded,
                    case_id=case_id,
                    context_version=context_version,
                    model_response=response,
                    actor="TEST",
                    created_at="2026-12-01T10:00:00+00:00",
                )
                self.assertEqual(
                    recorded["server_validation"]["effective_route"],
                    "MANUAL_REVIEW",
                    case_id,
                )
                self.assertEqual(
                    recorded["server_validation"]["status"],
                    "MANUAL_REVIEW_REQUIRED",
                    case_id,
                )
            self.assertEqual(
                seeded.execute(
                    "SELECT COUNT(*) FROM analysis_runs WHERE status = 'MANUAL_REVIEW_REQUIRED'"
                ).fetchone()[0],
                16,
            )

    def test_failure_after_restart_is_persisted_and_customer_never_receives_internal_data(self):
        result = self.record()
        self.connection.commit()
        self.connection.close()
        self.connection = connect_database(self.database_path)
        saved = self.connection.execute(
            "SELECT run_id, model_result_json, server_validation_json FROM analysis_runs WHERE run_id = ?",
            (result["run_id"],),
        ).fetchone()
        self.assertIsNotNone(json.loads(saved["model_result_json"])["model_result"])
        self.assertEqual(json.loads(saved["server_validation_json"])["status"], "PASS")

        client_app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-key",
                "DATABASE_PATH": str(self.database_path),
                "CUSTOMER_DEMO_CASE_ID": "RC-6001",
            }
        )
        client = client_app.test_client()
        self.assertEqual(client.post("/api/session/role", json={"role": CUSTOMER}).status_code, 200)
        customer_data = client.get("/api/cases/me").get_json()
        serialized = json.dumps(customer_data, ensure_ascii=False)
        for forbidden in (
            "analysis_runs",
            "server_validation",
            "manager_note",
            "manager_decisions",
            "audit_log",
            "return_history",
        ):
            self.assertNotIn(forbidden, serialized)
        self.assertEqual(
            client.post(
                f"/api/cases/{self.case_id}/decisions",
                json={
                    "analysis_run_id": result["run_id"],
                    "selected_route": "RECOMMEND_APPROVE",
                    "reason": None,
                },
            ).status_code,
            403,
        )

    def test_api_enforces_roles_and_records_unavailable_provider_without_fake_result(self):
        test_app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-key",
                "DATABASE_PATH": str(self.database_path),
                "CUSTOMER_DEMO_CASE_ID": "RC-6001",
                "YANDEX_API_KEY": None,
                "YANDEX_FOLDER_ID": None,
                "YANDEX_MODEL_URI": None,
            }
        )
        client = test_app.test_client()
        self.assertEqual(client.post("/api/session/role", json={"role": CUSTOMER}).status_code, 200)
        self.assertEqual(
            client.post(
                f"/api/cases/{self.case_id}/facts",
                json={
                    "item_line_id": "1",
                    "fact_key": "set_complete",
                    "value": "NO",
                    "reason": "Попытка клиента",
                },
            ).status_code,
            403,
        )
        self.assertEqual(
            client.post(
                f"/api/cases/{self.case_id}/messages",
                json={"body": "Не моё обращение."},
            ).status_code,
            404,
        )

        self.assertEqual(client.post("/api/session/role", json={"role": MANAGER}).status_code, 200)
        unavailable = client.post(f"/api/cases/{self.case_id}/analysis", json={})
        self.assertEqual(unavailable.status_code, 503)
        payload = unavailable.get_json()
        self.assertEqual(payload["error"], "analysis_provider_unavailable")
        failed_run = self.connection.execute(
            "SELECT status, model_result_json, error FROM analysis_runs WHERE run_id = ?",
            (payload["run_id"],),
        ).fetchone()
        self.assertEqual(failed_run["status"], "ERROR")
        self.assertIsNone(failed_run["model_result_json"])
        self.assertEqual(failed_run["error"], "provider_not_configured")
        self.assertEqual(
            client.post(
                f"/api/cases/{self.case_id}/messages",
                json={"body": "Менеджер не клиент."},
            ).status_code,
            403,
        )


if __name__ == "__main__":
    unittest.main()
