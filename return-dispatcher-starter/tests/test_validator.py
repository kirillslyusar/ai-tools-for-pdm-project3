import json
import tempfile
import unittest
from pathlib import Path

from database import connect_database, initialize_schema
from validator import validate_recommendation


FACTS = {
    "APPAREL": {
        "worn_outside_tryon": "NO",
        "tags_on_item": "YES",
        "set_complete": "YES",
    },
    "PERSONAL_ELECTRONICS": {
        "package_opened": "YES",
        "connected_to_personal_device": "NO",
        "used_as_intended": "NO",
        "item_damaged": "NO",
    },
    "HOME_GOODS": {
        "item_damaged": "NO",
        "installation_traces": "NO",
        "set_complete": "YES",
        "brief_assembly_or_test": "YES",
    },
    "HIGH_VALUE_ELECTRONICS": {
        "item_damaged": "NO",
        "turned_on_after_delivery": "YES",
    },
    "KITCHEN_APPLIANCES": {
        "item_damaged": "NO",
        "set_complete": "YES",
        "turned_on_after_delivery": "YES",
    },
    "WEARABLE_ELECTRONICS": {
        "set_complete": "YES",
        "protective_elements_intact": "YES",
        "connected_to_phone": "NO",
        "account_created": "NO",
        "user_data_added": "NO",
        "wear_traces": "NO",
    },
}

CATEGORY_RULES = {
    "APPAREL": "C-1",
    "PERSONAL_ELECTRONICS": "C-2",
    "HOME_GOODS": "C-3",
    "HIGH_VALUE_ELECTRONICS": "C-4",
    "KITCHEN_APPLIANCES": "C-5",
    "WEARABLE_ELECTRONICS": "C-6",
}


class ValidatorTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "validator.sqlite3"
        self.connection = connect_database(self.database_path)
        initialize_schema(self.connection)
        self.add_case()

    def tearDown(self):
        self.connection.close()
        self.temp_dir.cleanup()

    def add_case(
        self,
        *,
        case_id="CASE-TEST",
        category="APPAREL",
        price=12000,
        delivered="2026-01-01",
        opened="2026-01-15",
        context_version=1,
        order_number="ORDER-TEST",
        status="OPEN",
        line_id="1",
    ):
        self.connection.execute(
            """
            INSERT OR IGNORE INTO orders
                (order_number, customer_name, created_at, delivered_at, status, delivery_city)
            VALUES (?, 'Test Client', '2025-12-01', ?, 'DELIVERED', 'Test City')
            """,
            (order_number, delivered),
        )
        self.connection.execute(
            """
            INSERT OR IGNORE INTO order_items
                (order_number, line_id, sku, name, category, quantity, price_rub)
            VALUES (?, ?, ?, 'Test product', ?, 1, ?)
            """,
            (order_number, line_id, f"SKU-{line_id}", category, price),
        )
        self.connection.execute(
            """
            INSERT INTO cases
                (case_id, status, opened_at, channel, sender_name, order_number, subject,
                 context_version)
            VALUES (?, ?, ?, 'EMAIL', 'Test Sender', ?, 'Return request', ?)
            """,
            (case_id, status, opened, order_number, context_version),
        )
        self.connection.execute(
            """
            INSERT INTO case_messages
                (case_id, author_role, body, created_at, source)
            VALUES (?, 'CUSTOMER', 'Не подошёл товар; хочу вернуть.', ?, 'INITIAL_EMAIL')
            """,
            (case_id, opened),
        )
        self.connection.commit()

    def make_response(
        self,
        *,
        category="APPAREL",
        case_id="CASE-TEST",
        line_id="1",
        order_number="ORDER-TEST",
        route="RECOMMEND_APPROVE",
        reason_code="NOT_SUITABLE",
        fact_overrides=None,
        extra_facts=None,
        missing=None,
        questions=None,
        risks=None,
        rule_ids=None,
        history_candidates=None,
        history_conclusion="NONE_FOUND",
        sku=None,
    ):
        values = dict(FACTS[category])
        values["condition_description"] = "Товар осмотрен, видимых повреждений нет"
        values.update(fact_overrides or {})
        reason_text = {
            "NOT_SUITABLE": "Не подошёл товар",
            "DAMAGE": "Товар повреждён",
            "MALFUNCTION": "Товар не работает",
            "OTHER": "Есть другая причина",
            "UNKNOWN": "Основание не установлено",
        }[reason_code]
        quote_prefix = f"{reason_text}; хочу вернуть."
        message = self.connection.execute(
            "SELECT id FROM case_messages WHERE case_id = ? AND author_role = 'CUSTOMER'",
            (case_id,),
        ).fetchone()
        message_ref = str(message["id"])
        fact_entries = []
        for key, value in values.items():
            quote = f"Факт {key} = {value}."
            fact_entries.append(
                {
                    "item_line_id": line_id,
                    "key": key,
                    "value": value,
                    "source": (
                        None
                        if value in ("UNKNOWN", None)
                        else {
                            "kind": "CUSTOMER_MESSAGE",
                            "ref": message_ref,
                            "field": "body",
                            "quote": quote,
                        }
                    ),
                }
            )
        for fact in extra_facts or []:
            fact_entries.append(fact)

        body = " ".join(
            [quote_prefix]
            + [
                f"Факт {key} = {value}."
                for key, value in values.items()
                if value not in ("UNKNOWN", None)
            ]
            + [
                fact["source"]["quote"]
                for fact in (extra_facts or [])
                if fact.get("source") and fact["source"].get("quote")
            ]
        )
        self.connection.execute(
            "UPDATE case_messages SET body = ? WHERE case_id = ?",
            (body, case_id),
        )
        applied_rules = rule_ids or ["P-2", CATEGORY_RULES[category]]
        if category != "HIGH_VALUE_ELECTRONICS" or (
            self._price(order_number, line_id) < 30000
            and values.get("item_damaged") != "YES"
        ):
            applied_rules = list(applied_rules) + ["P-1"]
        applied_rules = list(dict.fromkeys(applied_rules))
        applied = [
            {
                "rule_id": rule_id,
                "fact_keys": [entry["key"] for entry in fact_entries],
                "rationale": f"Тестовое применение {rule_id}.",
            }
            for rule_id in applied_rules
        ]
        result = {
            "case_id": case_id,
            "items": [
                {
                    "line_id": line_id,
                    "candidate_line_ids": [],
                    "sku": sku or f"SKU-{line_id}",
                    "reason_code": reason_code,
                    "reason_detail": None if reason_code == "UNKNOWN" else reason_text,
                    "reason_source": (
                        None
                        if reason_code == "UNKNOWN"
                        else {
                            "kind": "CUSTOMER_MESSAGE",
                            "ref": message_ref,
                            "field": "body",
                            "quote": quote_prefix,
                        }
                    ),
                    "relevance": "Клиент просит вернуть товар.",
                }
            ],
            "facts": fact_entries,
            "route": route,
            "applied_rules": applied,
            "history_analysis": {
                "checked": True,
                "candidates": history_candidates or [],
                "conclusion": history_conclusion,
            },
            "missing_information": missing or [],
            "questions_for_customer": questions or [],
            "risks": risks or [],
            "route_rationale": "Тестовое обоснование маршрута.",
            "customer_draft": "Мы проверим обращение и сообщим следующий шаг в приложении.",
            "manager_note": "Тестовая внутренняя заметка.",
        }
        return {"model_result": result}

    def _price(self, order_number, line_id):
        row = self.connection.execute(
            "SELECT price_rub FROM order_items WHERE order_number = ? AND line_id = ?",
            (order_number, line_id),
        ).fetchone()
        return row["price_rub"]

    def validate(self, response, case_id="CASE-TEST", version=1):
        return validate_recommendation(
            self.connection,
            response,
            expected_case_id=case_id,
            analyzed_context_version=version,
            checked_at="2026-01-20T12:00:00+00:00",
        )

    def test_p1_day_fourteen_is_inclusive_for_standard_categories(self):
        for category in (
            "APPAREL",
            "PERSONAL_ELECTRONICS",
            "HOME_GOODS",
            "KITCHEN_APPLIANCES",
            "WEARABLE_ELECTRONICS",
        ):
            with self.subTest(category=category):
                if category != "APPAREL":
                    self.add_case(
                        case_id=f"CASE-{category}",
                        category=category,
                        order_number=f"ORDER-{category}",
                    )
                response = self.make_response(
                    category=category,
                    case_id="CASE-TEST" if category == "APPAREL" else f"CASE-{category}",
                    order_number="ORDER-TEST" if category == "APPAREL" else f"ORDER-{category}",
                )
                result = self.validate(
                    response,
                    case_id=response["model_result"]["case_id"],
                )
                expected_route = (
                    "MANUAL_REVIEW"
                    if category == "KITCHEN_APPLIANCES"
                    else "RECOMMEND_APPROVE"
                )
                expected_status = (
                    "MANUAL_REVIEW_REQUIRED"
                    if category == "KITCHEN_APPLIANCES"
                    else "PASS"
                )
                self.assertEqual(result["status"], expected_status)
                self.assertEqual(result["effective_route"], expected_route)

    def test_fifteenth_day_allows_denial_after_other_priority_checks(self):
        self.connection.execute(
            "UPDATE cases SET opened_at = '2026-01-16' WHERE case_id = 'CASE-TEST'"
        )
        self.connection.commit()
        response = self.make_response(route="RECOMMEND_DENY")
        result = self.validate(response)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["effective_route"], "RECOMMEND_DENY")
        self.assertIn("истёк", result["blocking_reasons"][0])

    def test_missing_information_precedes_deadline_denial(self):
        self.connection.execute(
            "UPDATE cases SET opened_at = '2026-01-20' WHERE case_id = 'CASE-TEST'"
        )
        self.connection.commit()
        missing = [
            {
                "item_line_id": "1",
                "field": "set_complete",
                "why": "Не подтверждён комплект.",
                "rule_ids": ["P-2", "C-1"],
            }
        ]
        response = self.make_response(
            route="NEED_MORE_INFORMATION",
            fact_overrides={"set_complete": "UNKNOWN"},
            missing=missing,
            questions=["Сохранены ли все части комплекта?"],
        )
        result = self.validate(response)
        self.assertEqual(result["status"], "NEED_INFORMATION")
        self.assertEqual(result["effective_route"], "NEED_MORE_INFORMATION")

    def test_same_day_is_not_treated_as_expired(self):
        self.connection.execute(
            "UPDATE cases SET opened_at = '2026-01-01' WHERE case_id = 'CASE-TEST'"
        )
        self.connection.commit()
        result = self.validate(self.make_response())
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["effective_route"], "RECOMMEND_APPROVE")

    def test_unknown_mandatory_fact_requests_only_that_fact(self):
        missing = [
            {
                "item_line_id": "1",
                "field": "set_complete",
                "why": "Нужны сведения о комплекте.",
                "rule_ids": ["P-2", "C-1"],
            }
        ]
        response = self.make_response(
            route="NEED_MORE_INFORMATION",
            fact_overrides={"set_complete": "UNKNOWN"},
            missing=missing,
            questions=["Сохранены ли все части комплекта?"],
        )
        result = self.validate(response)
        self.assertEqual(result["status"], "NEED_INFORMATION")
        self.assertEqual(result["effective_route"], "NEED_MORE_INFORMATION")

    def test_missing_general_condition_fact_requires_information(self):
        response = self.make_response(
            route="NEED_MORE_INFORMATION",
            fact_overrides={"condition_description": None},
            missing=[
                {
                    "item_line_id": "1",
                    "field": "condition_description",
                    "why": "Нужно установить состояние товара.",
                    "rule_ids": ["P-2", "C-1"],
                }
            ],
            questions=["Опишите, пожалуйста, состояние товара."],
        )
        result = self.validate(response)
        self.assertEqual(result["status"], "NEED_INFORMATION")
        self.assertEqual(result["effective_route"], "NEED_MORE_INFORMATION")

    def test_kitchen_technical_case_requires_power_on_fact(self):
        self.add_case(
            case_id="CASE-KITCHEN-MALFUNCTION",
            category="KITCHEN_APPLIANCES",
            order_number="ORDER-KITCHEN-MALFUNCTION",
        )
        missing = [
            {
                "item_line_id": "1",
                "field": "turned_on_after_delivery",
                "why": "Нужно установить, включали ли устройство.",
                "rule_ids": ["P-2", "C-5"],
            }
        ]
        response = self.make_response(
            category="KITCHEN_APPLIANCES",
            case_id="CASE-KITCHEN-MALFUNCTION",
            order_number="ORDER-KITCHEN-MALFUNCTION",
            route="NEED_MORE_INFORMATION",
            reason_code="MALFUNCTION",
            fact_overrides={"turned_on_after_delivery": "UNKNOWN"},
            missing=missing,
            questions=["Включали ли вы устройство после доставки?"],
        )
        result = self.validate(response, case_id="CASE-KITCHEN-MALFUNCTION")
        self.assertEqual(result["status"], "NEED_INFORMATION")
        self.assertEqual(result["effective_route"], "NEED_MORE_INFORMATION")

    def test_c1_confirmed_violation_supports_denial(self):
        response = self.make_response(
            route="RECOMMEND_DENY",
            fact_overrides={"worn_outside_tryon": "YES"},
        )
        result = self.validate(response)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["effective_route"], "RECOMMEND_DENY")

    def test_unsupported_reason_classification_warns_for_independent_c1_denial(self):
        response = self.make_response(
            route="NEED_MORE_INFORMATION",
            fact_overrides={"worn_outside_tryon": "YES"},
        )
        item = response["model_result"]["items"][0]
        item["reason_detail"] = "Клиент просит возврат"
        item["reason_source"]["quote"] = "хочу вернуть."

        result = self.validate(response)

        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["effective_route"], "RECOMMEND_DENY")
        classification = next(
            check for check in result["checks"]
            if check["check"] == "REASON_CLASSIFICATION"
        )
        self.assertEqual(classification["result"], "WARNING")
        self.assertNotIn(
            "Источник не подтверждает очевидное содержание основания NOT_SUITABLE.",
            result["blocking_reasons"],
        )
        self.assertTrue(
            any("несоответствие обязательным условиям C-1" in reason
                for reason in result["blocking_reasons"])
        )

    def test_unsupported_reason_classification_stays_manual_when_rule_depends_on_it(self):
        self.add_case(
            case_id="CASE-WEARABLE-REASON",
            category="WEARABLE_ELECTRONICS",
            order_number="ORDER-WEARABLE-REASON",
        )
        response = self.make_response(
            category="WEARABLE_ELECTRONICS",
            case_id="CASE-WEARABLE-REASON",
            order_number="ORDER-WEARABLE-REASON",
            route="RECOMMEND_DENY",
            fact_overrides={"connected_to_phone": "YES"},
        )
        item = response["model_result"]["items"][0]
        item["reason_detail"] = "Клиент просит возврат"
        item["reason_source"]["quote"] = "хочу вернуть."

        result = self.validate(response, case_id="CASE-WEARABLE-REASON")

        self.assertEqual(result["status"], "MANUAL_REVIEW_REQUIRED")
        self.assertEqual(result["effective_route"], "MANUAL_REVIEW")
        classification = next(
            check for check in result["checks"]
            if check["check"] == "REASON_CLASSIFICATION"
        )
        self.assertEqual(classification["result"], "MANUAL_REVIEW")
        self.assertIn(
            "Источник не подтверждает очевидное содержание основания NOT_SUITABLE.",
            result["blocking_reasons"],
        )

    def test_invalid_reason_source_quote_still_rejects_independent_denial(self):
        response = self.make_response(
            route="RECOMMEND_DENY",
            fact_overrides={"worn_outside_tryon": "YES"},
        )
        response["model_result"]["items"][0]["reason_source"]["quote"] = (
            "Цитата, которой нет в сообщении."
        )

        result = self.validate(response)

        self.assertEqual(result["status"], "REJECTED")
        self.assertIsNone(result["effective_route"])
        self.assertTrue(
            any(check["check"] == "FACT_SOURCES" and check["result"] == "FAIL"
                for check in result["checks"])
        )

    def test_processed_history_keeps_unsupported_reason_classification_blocking(self):
        response = self.make_response(
            route="NEED_MORE_INFORMATION",
            fact_overrides={"worn_outside_tryon": "YES"},
        )
        item = response["model_result"]["items"][0]
        item["reason_detail"] = "Клиент просит возврат"
        item["reason_source"]["quote"] = "хочу вернуть."
        self.connection.execute(
            """
            INSERT INTO return_history
                (record_id, order_number, item_line_id, reason_code, reason_detail,
                 status, authorization_reference, opened_at, closed_at)
            VALUES ('H-REASON-DEPENDENCY', 'ORDER-TEST', '1', 'NOT_SUITABLE',
                    'Другой размер', 'RETURN_DENIED', NULL, '2026-01-02', '2026-01-03')
            """
        )
        self.connection.commit()

        result = self.validate(response)

        self.assertEqual(result["effective_route"], "MANUAL_REVIEW")
        classification = next(
            check for check in result["checks"]
            if check["check"] == "REASON_CLASSIFICATION"
        )
        self.assertEqual(classification["result"], "MANUAL_REVIEW")

    def test_personal_electronics_connected_for_not_suitable_is_denied(self):
        self.add_case(
            case_id="CASE-PERSONAL",
            category="PERSONAL_ELECTRONICS",
            order_number="ORDER-PERSONAL",
        )
        response = self.make_response(
            category="PERSONAL_ELECTRONICS",
            case_id="CASE-PERSONAL",
            order_number="ORDER-PERSONAL",
            route="RECOMMEND_DENY",
            fact_overrides={"connected_to_personal_device": "YES"},
        )
        result = self.validate(response, case_id="CASE-PERSONAL")
        self.assertEqual(result["effective_route"], "RECOMMEND_DENY")
        self.assertEqual(result["status"], "PASS")

    def test_opened_package_without_use_does_not_block_recommendation(self):
        self.add_case(
            case_id="CASE-PERSONAL-OPEN",
            category="PERSONAL_ELECTRONICS",
            order_number="ORDER-PERSONAL-OPEN",
        )
        response = self.make_response(
            category="PERSONAL_ELECTRONICS",
            case_id="CASE-PERSONAL-OPEN",
            order_number="ORDER-PERSONAL-OPEN",
        )
        result = self.validate(response, case_id="CASE-PERSONAL-OPEN")
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["effective_route"], "RECOMMEND_APPROVE")

    def test_home_goods_damage_is_sent_for_manual_review(self):
        self.add_case(
            case_id="CASE-HOME",
            category="HOME_GOODS",
            order_number="ORDER-HOME",
        )
        response = self.make_response(
            category="HOME_GOODS",
            case_id="CASE-HOME",
            order_number="ORDER-HOME",
            route="MANUAL_REVIEW",
            fact_overrides={"item_damaged": "YES"},
        )
        result = self.validate(response, case_id="CASE-HOME")
        self.assertEqual(result["status"], "MANUAL_REVIEW_REQUIRED")
        self.assertEqual(result["effective_route"], "MANUAL_REVIEW")

    def test_damage_without_a_specific_automatic_rule_requires_manual_review(self):
        self.add_case(
            case_id="CASE-KITCHEN-DAMAGE",
            category="KITCHEN_APPLIANCES",
            order_number="ORDER-KITCHEN-DAMAGE",
        )
        response = self.make_response(
            category="KITCHEN_APPLIANCES",
            case_id="CASE-KITCHEN-DAMAGE",
            order_number="ORDER-KITCHEN-DAMAGE",
            route="MANUAL_REVIEW",
            reason_code="DAMAGE",
            fact_overrides={"item_damaged": "YES"},
        )
        result = self.validate(response, case_id="CASE-KITCHEN-DAMAGE")
        self.assertEqual(result["status"], "MANUAL_REVIEW_REQUIRED")
        self.assertEqual(result["effective_route"], "MANUAL_REVIEW")

    def test_high_value_price_threshold_and_lower_price_both_require_review(self):
        for price in (29999, 30000):
            with self.subTest(price=price):
                case_id = f"CASE-HIGH-{price}"
                order_number = f"ORDER-HIGH-{price}"
                self.add_case(
                    case_id=case_id,
                    category="HIGH_VALUE_ELECTRONICS",
                    price=price,
                    order_number=order_number,
                )
                response = self.make_response(
                    category="HIGH_VALUE_ELECTRONICS",
                    case_id=case_id,
                    order_number=order_number,
                    route="MANUAL_REVIEW",
                )
                result = self.validate(response, case_id=case_id)
                self.assertEqual(result["status"], "MANUAL_REVIEW_REQUIRED")
                self.assertEqual(result["effective_route"], "MANUAL_REVIEW")
                if price == 29999:
                    deadline_check = next(check for check in result["checks"] if check["check"] == "DEADLINE")
                    self.assertIn("P-1", deadline_check["message"])

    def test_wearable_use_is_sufficient_denial_even_when_protective_fact_is_missing(self):
        self.add_case(
            case_id="CASE-WEARABLE",
            category="WEARABLE_ELECTRONICS",
            order_number="ORDER-WEARABLE",
        )
        for sufficient_fact in ("connected_to_phone", "account_created", "user_data_added"):
            with self.subTest(sufficient_fact=sufficient_fact):
                facts = {
                    "protective_elements_intact": "UNKNOWN",
                    sufficient_fact: "YES",
                }
                response = self.make_response(
                    category="WEARABLE_ELECTRONICS",
                    case_id="CASE-WEARABLE",
                    order_number="ORDER-WEARABLE",
                    route="RECOMMEND_DENY",
                    fact_overrides=facts,
                )
                result = self.validate(response, case_id="CASE-WEARABLE")
                self.assertEqual(result["status"], "PASS")
                self.assertEqual(result["effective_route"], "RECOMMEND_DENY")
                mandatory = next(
                    check for check in result["checks"] if check["check"] == "MANDATORY_FACTS"
                )
                self.assertEqual(mandatory["result"], "PASS")

    def test_high_value_risk_is_nonblocking_when_trusted_category_disproves_it(self):
        self.add_case(
            case_id="CASE-WEARABLE-HIGH-RISK",
            category="WEARABLE_ELECTRONICS",
            order_number="ORDER-WEARABLE-HIGH-RISK",
        )
        risk = {
            "type": "HIGH_VALUE",
            "description": "Модель классифицировала использование как риск высокой стоимости.",
            "item_line_id": "1",
            "fact_keys": ["connected_to_phone"],
        }
        response = self.make_response(
            category="WEARABLE_ELECTRONICS",
            case_id="CASE-WEARABLE-HIGH-RISK",
            order_number="ORDER-WEARABLE-HIGH-RISK",
            route="RECOMMEND_DENY",
            fact_overrides={"connected_to_phone": "YES"},
            risks=[risk],
        )
        response["model_result"]["applied_rules"].append(
            {
                "rule_id": "P-6",
                "fact_keys": ["connected_to_phone"],
                "rationale": "Модель связала P-6 с заявленным риском.",
            }
        )

        result = self.validate(response, case_id="CASE-WEARABLE-HIGH-RISK")

        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["effective_route"], "RECOMMEND_DENY")
        applicability = next(
            check for check in result["checks"]
            if check["check"] == "RISK_APPLICABILITY"
        )
        self.assertEqual(applicability["result"], "WARNING")
        self.assertIn("категория позиции — WEARABLE_ELECTRONICS", applicability["message"])
        rule_check = next(
            check for check in result["checks"]
            if check["check"] == "RULE_APPLICABILITY"
        )
        self.assertEqual(rule_check["result"], "WARNING")
        self.assertIn("все заявленные моделью риски", rule_check["message"])
        self.assertEqual(response["model_result"]["risks"], [risk])

    def test_high_value_risk_remains_manual_when_applicability_is_confirmed_or_unknown(self):
        risk = {
            "type": "HIGH_VALUE",
            "description": "Указан риск для дорогой электроники.",
            "item_line_id": "1",
            "fact_keys": ["item_damaged"],
        }
        for price, damage in ((30000, "NO"), (20000, "UNKNOWN")):
            with self.subTest(price=price, damage=damage):
                case_id = f"CASE-HIGH-RISK-{price}"
                order_number = f"ORDER-HIGH-RISK-{price}"
                self.add_case(
                    case_id=case_id,
                    category="HIGH_VALUE_ELECTRONICS",
                    price=price,
                    order_number=order_number,
                )
                response = self.make_response(
                    category="HIGH_VALUE_ELECTRONICS",
                    case_id=case_id,
                    order_number=order_number,
                    route="MANUAL_REVIEW",
                    fact_overrides={"item_damaged": damage},
                    risks=[risk],
                )

                result = self.validate(response, case_id=case_id)

                self.assertEqual(result["effective_route"], "MANUAL_REVIEW")
                applicability = next(
                    check for check in result["checks"]
                    if check["check"] == "RISK_APPLICABILITY"
                )
                self.assertEqual(applicability["result"], "MANUAL_REVIEW")

    def test_wearable_use_does_not_deny_for_an_unrelated_reason_code(self):
        self.add_case(
            case_id="CASE-WEARABLE-OTHER",
            category="WEARABLE_ELECTRONICS",
            order_number="ORDER-WEARABLE-OTHER",
        )
        response = self.make_response(
            category="WEARABLE_ELECTRONICS",
            case_id="CASE-WEARABLE-OTHER",
            order_number="ORDER-WEARABLE-OTHER",
            route="MANUAL_REVIEW",
            reason_code="OTHER",
            fact_overrides={"connected_to_phone": "YES"},
        )
        result = self.validate(response, case_id="CASE-WEARABLE-OTHER")
        self.assertEqual(result["effective_route"], "MANUAL_REVIEW")

    def test_wearable_short_inspection_without_use_remains_approvable(self):
        self.add_case(
            case_id="CASE-WEARABLE-INSPECTION",
            category="WEARABLE_ELECTRONICS",
            order_number="ORDER-WEARABLE-INSPECTION",
        )
        response = self.make_response(
            category="WEARABLE_ELECTRONICS",
            case_id="CASE-WEARABLE-INSPECTION",
            order_number="ORDER-WEARABLE-INSPECTION",
            route="RECOMMEND_APPROVE",
        )
        result = self.validate(response, case_id="CASE-WEARABLE-INSPECTION")
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["effective_route"], "RECOMMEND_APPROVE")

    def test_conflicting_structured_facts_require_manual_review(self):
        extra = {
            "item_line_id": "1",
            "key": "worn_outside_tryon",
            "value": "YES",
            "source": {
                "kind": "CUSTOMER_MESSAGE",
                "ref": "1",
                "field": "body",
                "quote": "Факт worn_outside_tryon = YES.",
            },
        }
        response = self.make_response(
            route="MANUAL_REVIEW",
            extra_facts=[extra],
        )
        result = self.validate(response)
        self.assertEqual(result["effective_route"], "MANUAL_REVIEW")
        self.assertTrue(any("Противоречивые" in reason for reason in result["blocking_reasons"]))

    def test_exact_quote_with_opposite_explicit_meaning_requires_manual_review(self):
        response = self.make_response(
            route="MANUAL_REVIEW",
            fact_overrides={"worn_outside_tryon": "YES"},
        )
        quote = "Вне примерки не носил."
        response["model_result"]["facts"][0]["source"]["quote"] = quote
        body = self.connection.execute(
            "SELECT body FROM case_messages WHERE case_id = 'CASE-TEST'"
        ).fetchone()["body"]
        self.connection.execute(
            "UPDATE case_messages SET body = ? WHERE case_id = 'CASE-TEST'",
            (f"{body} {quote}",),
        )
        self.connection.commit()
        result = self.validate(response)
        self.assertEqual(result["effective_route"], "MANUAL_REVIEW")
        self.assertTrue(any("Цитата противоречит" in reason for reason in result["blocking_reasons"]))

    def test_manager_corrected_fact_conflict_blocks_automatic_route(self):
        self.connection.execute(
            """
            INSERT INTO case_facts
                (case_id, item_line_id, fact_key, value_type, value, is_current, created_at)
            VALUES ('CASE-TEST', '1', 'worn_outside_tryon', 'ENUM', 'YES', 1, '2026-01-15')
            """
        )
        self.connection.commit()
        result = self.validate(self.make_response(route="MANUAL_REVIEW"))
        self.assertEqual(result["effective_route"], "MANUAL_REVIEW")
        self.assertTrue(any("сохранённым менеджером" in reason for reason in result["blocking_reasons"]))

    def test_invalid_source_quote_is_rejected(self):
        response = self.make_response()
        response["model_result"]["facts"][0]["source"]["quote"] = "Этой цитаты нет."
        result = self.validate(response)
        self.assertEqual(result["status"], "REJECTED")
        comparison = next(
            check for check in result["checks"]
            if check["check"] == "ROUTE_COMPARISON"
        )
        self.assertEqual(comparison["result"], "NOT_RUN")

    def test_customer_draft_cannot_claim_a_final_decision(self):
        response = self.make_response()
        response["model_result"]["customer_draft"] = "Возврат одобрен."
        result = self.validate(response)
        self.assertEqual(result["status"], "REJECTED")

    def test_model_route_disagreement_does_not_block_server_approval(self):
        response = self.make_response(route="RECOMMEND_DENY")
        result = self.validate(response)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["effective_route"], "RECOMMEND_APPROVE")
        comparison = next(
            check for check in result["checks"]
            if check["check"] == "ROUTE_COMPARISON"
        )
        self.assertEqual(comparison["result"], "DISAGREEMENT")
        self.assertIn("RECOMMEND_DENY", comparison["message"])
        self.assertFalse(
            any("Маршрут модели" in reason for reason in result["blocking_reasons"])
        )

    def test_model_information_request_disagreement_does_not_block_server_approval(self):
        response = self.make_response(route="NEED_MORE_INFORMATION")
        result = self.validate(response)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["effective_route"], "RECOMMEND_APPROVE")
        comparison = next(
            check for check in result["checks"]
            if check["check"] == "ROUTE_COMPARISON"
        )
        self.assertEqual(comparison["result"], "DISAGREEMENT")
        self.assertIn("Обязательные сведения подтверждены", comparison["message"])
        self.assertEqual(result["blocking_reasons"], [])

    def test_approval_is_replaced_by_information_request_when_facts_are_missing(self):
        response = self.make_response(
            fact_overrides={"set_complete": "UNKNOWN"},
            missing=[
                {
                    "item_line_id": "1",
                    "field": "set_complete",
                    "why": "Нужно уточнить комплект.",
                    "rule_ids": ["P-2", "C-1"],
                }
            ],
        )
        result = self.validate(response)
        self.assertEqual(result["status"], "NEED_INFORMATION")
        self.assertEqual(result["effective_route"], "NEED_MORE_INFORMATION")
        comparison = next(
            check for check in result["checks"]
            if check["check"] == "ROUTE_COMPARISON"
        )
        self.assertEqual(comparison["result"], "DISAGREEMENT")
        self.assertFalse(
            any("Маршрут модели" in reason for reason in result["blocking_reasons"])
        )

    def test_approval_disagreement_with_server_denial_is_nonblocking(self):
        response = self.make_response(
            route="RECOMMEND_APPROVE",
            fact_overrides={"worn_outside_tryon": "YES"},
        )
        result = self.validate(response)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["effective_route"], "RECOMMEND_DENY")
        comparison = next(
            check for check in result["checks"]
            if check["check"] == "ROUTE_COMPARISON"
        )
        self.assertEqual(comparison["result"], "DISAGREEMENT")
        self.assertIn("C-1", comparison["message"])
        self.assertFalse(
            any("Маршрут модели" in reason for reason in result["blocking_reasons"])
        )

    def test_approval_disagreement_with_server_manual_review_is_nonblocking(self):
        self.connection.execute(
            """
            UPDATE order_items
            SET category = 'HIGH_VALUE_ELECTRONICS', price_rub = 30000
            WHERE order_number = 'ORDER-TEST' AND line_id = '1'
            """
        )
        self.connection.commit()
        response = self.make_response(
            category="HIGH_VALUE_ELECTRONICS",
            route="RECOMMEND_APPROVE",
        )
        result = self.validate(response)
        self.assertEqual(result["status"], "MANUAL_REVIEW_REQUIRED")
        self.assertEqual(result["effective_route"], "MANUAL_REVIEW")
        comparison = next(
            check for check in result["checks"]
            if check["check"] == "ROUTE_COMPARISON"
        )
        self.assertEqual(comparison["result"], "DISAGREEMENT")
        manual_check = next(
            check for check in result["checks"]
            if check["check"] == "MANUAL_REVIEW"
        )
        self.assertEqual(manual_check["result"], "MANUAL_REVIEW")
        self.assertIn("30000", comparison["message"])
        self.assertFalse(
            any("Маршрут модели" in reason for reason in result["blocking_reasons"])
        )

    def test_other_route_consistency_errors_still_reject(self):
        response = self.make_response(questions=["Лишний вопрос?"])
        result = self.validate(response)
        self.assertEqual(result["status"], "REJECTED")
        comparison = next(
            check for check in result["checks"]
            if check["check"] == "ROUTE_COMPARISON"
        )
        self.assertEqual(comparison["result"], "PASS")

    def test_nonexistent_rule_is_rejected(self):
        response = self.make_response()
        response["model_result"]["applied_rules"][0]["rule_id"] = "C-9"
        result = self.validate(response)
        self.assertEqual(result["status"], "REJECTED")

    def test_non_applicable_category_rule_is_rejected(self):
        response = self.make_response(rule_ids=["P-2", "C-2"])
        result = self.validate(response)
        self.assertEqual(result["status"], "REJECTED")

    def test_malformed_contract_and_wrong_case_id_are_rejected(self):
        malformed = self.make_response()
        del malformed["model_result"]["manager_note"]
        self.assertEqual(self.validate(malformed)["status"], "REJECTED")
        wrong_case = self.make_response()
        wrong_case["model_result"]["case_id"] = "CASE-OTHER"
        self.assertEqual(self.validate(wrong_case)["status"], "REJECTED")

    def test_wrong_item_and_sku_are_rejected(self):
        wrong_line = self.make_response(line_id="NOT-IN-ORDER")
        self.assertEqual(self.validate(wrong_line)["status"], "REJECTED")
        wrong_sku = self.make_response(sku="WRONG-SKU")
        self.assertEqual(self.validate(wrong_sku)["status"], "REJECTED")

    def test_stale_context_is_not_usable(self):
        self.connection.execute(
            "UPDATE cases SET context_version = 2 WHERE case_id = 'CASE-TEST'"
        )
        self.connection.commit()
        result = self.validate(self.make_response(), version=1)
        self.assertEqual(result["status"], "STALE_CONTEXT")
        self.assertIsNone(result["effective_route"])

    def test_exact_existing_authorization_is_a_duplicate(self):
        self.connection.execute(
            """
            INSERT INTO cases
                (case_id, status, opened_at, channel, sender_name, order_number, subject)
            VALUES ('CASE-OLD', 'RETURN_AUTHORIZED', '2026-01-10', 'EMAIL',
                    'Old Sender', 'ORDER-TEST', 'Old request')
            """
        )
        self.connection.execute(
            "INSERT INTO return_authorizations (authorization_id, case_id, created_at) "
            "VALUES ('AUTH-OLD', 'CASE-OLD', '2026-01-11')"
        )
        self.connection.execute(
            """
            INSERT INTO return_authorization_items
                (authorization_id, order_number, line_id, reason_code, reason_key)
            VALUES ('AUTH-OLD', 'ORDER-TEST', '1', 'NOT_SUITABLE',
                    'NOT_SUITABLE:не подошёл товар')
            """
        )
        self.connection.commit()
        response = self.make_response(route="DUPLICATE_OR_PROCESSED")
        result = self.validate(response)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["effective_route"], "DUPLICATE_OR_PROCESSED")

    def test_same_item_with_different_reason_is_not_a_duplicate(self):
        self.connection.execute(
            """
            INSERT INTO return_history
                (record_id, order_number, item_line_id, reason_code, reason_detail,
                 status, authorization_reference, opened_at, closed_at)
            VALUES ('H-DIFFERENT', 'ORDER-TEST', '1', 'DAMAGE', 'Товар повреждён',
                    'RETURN_AUTHORIZED', 'AUTH-REF', '2026-01-10', '2026-01-11')
            """
        )
        self.connection.commit()
        result = self.validate(self.make_response())
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["effective_route"], "RECOMMEND_APPROVE")

    def test_exact_historical_match_is_a_duplicate(self):
        self.connection.execute(
            """
            INSERT INTO return_history
                (record_id, order_number, item_line_id, reason_code, reason_detail,
                 status, authorization_reference, opened_at, closed_at)
            VALUES ('H-EXACT', 'ORDER-TEST', '1', 'NOT_SUITABLE', 'Не подошёл товар',
                    'RETURN_AUTHORIZED', 'AUTH-REF', '2026-01-10', '2026-01-11')
            """
        )
        self.connection.commit()
        result = self.validate(self.make_response(route="DUPLICATE_OR_PROCESSED"))
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["effective_route"], "DUPLICATE_OR_PROCESSED")

    def test_legacy_history_without_line_id_and_unmapped_reason_requires_manual_review(self):
        self.connection.execute(
            """
            INSERT INTO return_history
                (record_id, order_number, item_line_id, reason_code, reason_detail,
                 status, authorization_reference, opened_at, closed_at)
            VALUES ('H-OLD', 'ORDER-TEST', NULL, 'LEGACY_CODE', 'Old summary',
                    'RETURN_AUTHORIZED', 'AUTH-REF', '2026-01-10', '2026-01-11')
            """
        )
        self.connection.commit()
        result = self.validate(self.make_response(route="MANUAL_REVIEW"))
        self.assertEqual(result["status"], "MANUAL_REVIEW_REQUIRED")
        self.assertEqual(result["effective_route"], "MANUAL_REVIEW")

    def test_legacy_history_without_line_id_matches_single_order_item_and_reason(self):
        self.connection.execute(
            "UPDATE order_items SET name = 'Кофемолка Точка' "
            "WHERE order_number = 'ORDER-TEST' AND line_id = '1'"
        )
        self.connection.execute(
            """
            INSERT INTO return_history
                (record_id, order_number, item_line_id, reason_code, reason_detail,
                 status, authorization_reference, opened_at, closed_at)
            VALUES ('H-LEGACY-MATCH', 'ORDER-TEST', NULL, 'ITEM_DOES_NOT_WORK',
                    'По обращению о неработающей кофемолке подтверждён возврат.',
                    'RETURN_AUTHORIZED', 'AUTH-OLD', '2026-01-10', '2026-01-11')
            """
        )
        self.connection.commit()
        response = self.make_response(
            route="DUPLICATE_OR_PROCESSED",
            reason_code="MALFUNCTION",
        )
        result = self.validate(response)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["effective_route"], "DUPLICATE_OR_PROCESSED")
        self.assertIsNone(
            self.connection.execute(
                "SELECT item_line_id FROM return_history WHERE record_id = 'H-LEGACY-MATCH'"
            ).fetchone()["item_line_id"]
        )

    def test_legacy_history_without_line_id_matches_unique_product_among_multiple_items(self):
        self.connection.execute(
            "UPDATE order_items SET name = 'Настольный органайзер' "
            "WHERE order_number = 'ORDER-TEST' AND line_id = '1'"
        )
        self.connection.execute(
            """
            INSERT INTO order_items
                (order_number, line_id, sku, name, category, quantity, price_rub)
            VALUES ('ORDER-TEST', '2', 'SKU-COFFEE', 'Кофемолка Точка',
                    'KITCHEN_APPLIANCES', 1, 5600)
            """
        )
        self.connection.execute(
            """
            INSERT INTO return_history
                (record_id, order_number, item_line_id, reason_code, reason_detail,
                 status, authorization_reference, opened_at, closed_at)
            VALUES ('H-LEGACY-MULTI', 'ORDER-TEST', NULL, 'ITEM_DOES_NOT_WORK',
                    'По обращению о неработающей кофемолке подтверждён возврат.',
                    'RETURN_AUTHORIZED', 'AUTH-OLD', '2026-01-10', '2026-01-11')
            """
        )
        self.connection.commit()
        response = self.make_response(
            category="KITCHEN_APPLIANCES",
            line_id="2",
            route="DUPLICATE_OR_PROCESSED",
            reason_code="MALFUNCTION",
            sku="SKU-COFFEE",
        )
        result = self.validate(response)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["effective_route"], "DUPLICATE_OR_PROCESSED")

    def test_legacy_history_without_line_id_and_ambiguous_product_requires_manual_review(self):
        self.connection.execute(
            "UPDATE order_items SET name = 'Кофемолка Точка' "
            "WHERE order_number = 'ORDER-TEST' AND line_id = '1'"
        )
        self.connection.execute(
            """
            INSERT INTO order_items
                (order_number, line_id, sku, name, category, quantity, price_rub)
            VALUES ('ORDER-TEST', '2', 'SKU-GRINDER-2', 'Кофемолка Вектор',
                    'KITCHEN_APPLIANCES', 1, 6200)
            """
        )
        self.connection.execute(
            """
            INSERT INTO return_history
                (record_id, order_number, item_line_id, reason_code, reason_detail,
                 status, authorization_reference, opened_at, closed_at)
            VALUES ('H-LEGACY-AMBIGUOUS', 'ORDER-TEST', NULL, 'ITEM_DOES_NOT_WORK',
                    'По обращению о неработающей кофемолке подтверждён возврат.',
                    'RETURN_AUTHORIZED', 'AUTH-OLD', '2026-01-10', '2026-01-11')
            """
        )
        self.connection.commit()
        response = self.make_response(
            route="MANUAL_REVIEW",
            reason_code="MALFUNCTION",
        )
        result = self.validate(response)
        self.assertEqual(result["status"], "MANUAL_REVIEW_REQUIRED")
        self.assertEqual(result["effective_route"], "MANUAL_REVIEW")
        self.assertTrue(
            any("однозначно сопоставить" in reason for reason in result["blocking_reasons"])
        )

    def test_legacy_history_with_same_product_but_different_reason_is_not_duplicate(self):
        self.connection.execute(
            "UPDATE order_items SET name = 'Кофемолка Точка' "
            "WHERE order_number = 'ORDER-TEST' AND line_id = '1'"
        )
        self.connection.execute(
            """
            INSERT INTO return_history
                (record_id, order_number, item_line_id, reason_code, reason_detail,
                 status, authorization_reference, opened_at, closed_at)
            VALUES ('H-LEGACY-OTHER-REASON', 'ORDER-TEST', NULL, 'DAMAGED_BOWL',
                    'По обращению о повреждённой чаше подтверждён возврат.',
                    'RETURN_AUTHORIZED', 'AUTH-OLD', '2026-01-10', '2026-01-11')
            """
        )
        self.connection.commit()
        result = self.validate(self.make_response())
        self.assertEqual(result["effective_route"], "RECOMMEND_APPROVE")
        duplicate_check = next(
            check for check in result["checks"] if check["check"] == "DUPLICATE_CHECK"
        )
        self.assertEqual(duplicate_check["result"], "PASS")

    def test_information_history_is_not_a_duplicate(self):
        self.connection.execute(
            """
            INSERT INTO return_history
                (record_id, order_number, item_line_id, reason_code, reason_detail,
                 status, authorization_reference, opened_at, closed_at)
            VALUES ('H-INFO', 'ORDER-TEST', NULL, 'OTHER', 'Different information request',
                    'INFORMATION_PROVIDED', NULL, '2026-01-10', '2026-01-11')
            """
        )
        self.connection.commit()
        result = self.validate(self.make_response())
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["effective_route"], "RECOMMEND_APPROVE")

    def test_duplicate_precedes_expired_deadline(self):
        self.connection.execute(
            "UPDATE cases SET opened_at = '2026-01-20' WHERE case_id = 'CASE-TEST'"
        )
        self.connection.execute(
            """
            INSERT INTO cases
                (case_id, status, opened_at, channel, sender_name, order_number, subject)
            VALUES ('CASE-OLD', 'RETURN_AUTHORIZED', '2026-01-10', 'EMAIL',
                    'Old Sender', 'ORDER-TEST', 'Old request')
            """
        )
        self.connection.execute(
            "INSERT INTO return_authorizations (authorization_id, case_id, created_at) "
            "VALUES ('AUTH-OLD', 'CASE-OLD', '2026-01-11')"
        )
        self.connection.execute(
            """
            INSERT INTO return_authorization_items
                (authorization_id, order_number, line_id, reason_code, reason_key)
            VALUES ('AUTH-OLD', 'ORDER-TEST', '1', 'NOT_SUITABLE',
                    'NOT_SUITABLE:не подошёл товар')
            """
        )
        self.connection.commit()
        response = self.make_response(
            route="DUPLICATE_OR_PROCESSED",
            risks=[
                {
                    "type": "CONFLICTING_FACTS",
                    "description": "Есть противоречивые сведения.",
                    "item_line_id": "1",
                    "fact_keys": ["set_complete"],
                }
            ],
        )
        result = self.validate(response)
        self.assertEqual(result["effective_route"], "DUPLICATE_OR_PROCESSED")
        self.assertEqual(result["status"], "PASS")

    def test_manual_review_precedes_missing_facts_and_expiry(self):
        self.connection.execute(
            "UPDATE cases SET opened_at = '2026-01-20' WHERE case_id = 'CASE-TEST'"
        )
        self.connection.commit()
        response = self.make_response(
            route="MANUAL_REVIEW",
            fact_overrides={"set_complete": "UNKNOWN"},
            risks=[
                {
                    "type": "CONFLICTING_FACTS",
                    "description": "Письмо содержит противоречие.",
                    "item_line_id": "1",
                    "fact_keys": ["set_complete"],
                }
            ],
        )
        result = self.validate(response)
        self.assertEqual(result["status"], "MANUAL_REVIEW_REQUIRED")
        self.assertEqual(result["effective_route"], "MANUAL_REVIEW")

    def test_server_validation_does_not_mutate_database(self):
        before = {
            table: self.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in (
                "cases",
                "case_messages",
                "analysis_runs",
                "manager_decisions",
                "return_authorizations",
                "audit_log",
            )
        }
        self.validate(self.make_response())
        after = {
            table: self.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in before
        }
        self.assertEqual(before, after)

    def test_json_text_input_is_supported(self):
        response = self.make_response()
        result = self.validate(json.dumps(response, ensure_ascii=False))
        self.assertEqual(result["status"], "PASS")


if __name__ == "__main__":
    unittest.main()
