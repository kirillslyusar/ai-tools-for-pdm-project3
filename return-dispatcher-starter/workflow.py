import copy
import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone

from validator import (
    COMMON_FACTS,
    ENUM_FACTS_BY_CATEGORY,
    STRING_FACTS_BY_CATEGORY,
    build_customer_questions,
    normalize_reason_key,
    validate_recommendation,
)


TERMINAL_STATES = {"RETURN_AUTHORIZED", "RETURN_DENIED", "CLOSED_DUPLICATE"}
ROUTE_TARGETS = {
    "RECOMMEND_APPROVE": "RETURN_AUTHORIZED",
    "RECOMMEND_DENY": "RETURN_DENIED",
    "NEED_MORE_INFORMATION": "AWAITING_INFORMATION",
    "MANUAL_REVIEW": "UNDER_MANUAL_REVIEW",
    "DUPLICATE_OR_PROCESSED": "CLOSED_DUPLICATE",
}
ALLOWED_TRANSITIONS = {
    "OPEN": {"AWAITING_DECISION", "AWAITING_INFORMATION", "UNDER_MANUAL_REVIEW"},
    "AWAITING_INFORMATION": {"OPEN", "UNDER_MANUAL_REVIEW"},
    "UNDER_MANUAL_REVIEW": {
        "OPEN",
        "AWAITING_INFORMATION",
        "AWAITING_DECISION",
    },
    "AWAITING_DECISION": {
        "OPEN",
        "AWAITING_INFORMATION",
        "UNDER_MANUAL_REVIEW",
        "RETURN_AUTHORIZED",
        "RETURN_DENIED",
        "CLOSED_DUPLICATE",
    },
}
FACT_KEYS_BY_CATEGORY = {
    category: enum_keys
    | STRING_FACTS_BY_CATEGORY.get(category, set())
    | COMMON_FACTS
    for category, enum_keys in ENUM_FACTS_BY_CATEGORY.items()
}
CLAIM_DIAGNOSTIC_FIELDS = re.compile(
    r"(?:response|case_lookup|proposed_route|"
    r"(?:item|fact|risk)_claims\[\d{1,6}\])"
    r"(?:\.(?:line_id|candidate_line_ids|reason_code|reason_detail|"
    r"reason_excerpt_id|relevance|item_line_id|key|value|excerpt_id|"
    r"type|description|fact_keys))?"
    r"(?:\[\d{1,6}\])?"
)
CLAIM_DIAGNOSTIC_VIOLATIONS = {
    "wrong_type",
    "field_set_mismatch",
    "empty_string",
    "required_excerpt_missing",
    "empty_excerpt_id",
    "unknown_excerpt_id",
    "unsupported_route",
    "not_found",
    "invalid_candidate_id",
    "duplicate_candidate_ids",
    "duplicate_item_claim",
    "unsupported_reason_code",
    "unsupported_fact_key",
    "unsupported_risk_type",
    "invalid_description",
}
SAFE_DIAGNOSTIC_TYPES = {
    "array",
    "boolean",
    "integer",
    "null",
    "number",
    "object",
    "string",
    "unsupported",
    "not_found",
}
SAFE_CLAIM_FIELD_NAMES = {
    "candidate_line_ids",
    "description",
    "excerpt_id",
    "fact_claims",
    "fact_keys",
    "item_claims",
    "item_line_id",
    "key",
    "line_id",
    "proposed_route",
    "reason_code",
    "reason_detail",
    "reason_excerpt_id",
    "relevance",
    "risk_claims",
    "type",
    "value",
}
SAFE_ACTUAL_KEYS = {
    "type",
    "empty",
    "catalog_match",
    "length",
    "duplicate_count",
    "duplicate",
    "recognized",
    "allowed",
    "unexpected_field_count",
    "missing_fields",
}
SAFE_TRANSPORT_TYPES = {
    "BrokenPipeError",
    "ConnectionAbortedError",
    "ConnectionError",
    "ConnectionRefusedError",
    "ConnectionResetError",
    "HTTPError",
    "OSError",
    "SSLError",
    "str",
    "TimeoutError",
    "URLError",
    "gaierror",
    "herror",
}
SAFE_TRANSPORT_STAGES = {"http_response", "request", "response_body"}
TRANSPORT_ERROR_CODES = {
    "provider_auth_error",
    "provider_network_error",
    "provider_rate_limited",
    "provider_request_rejected",
    "provider_timeout",
    "provider_unavailable",
}
MAX_AUDIT_DIAGNOSTIC_BYTES = 2048


class WorkflowError(ValueError):
    def __init__(self, code, message, status_code=400):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def _safe_claim_actual(value):
    if isinstance(value, str):
        return value if value in SAFE_DIAGNOSTIC_TYPES else None
    if not isinstance(value, dict) or set(value) - SAFE_ACTUAL_KEYS:
        return None
    safe = {}
    for key, actual in value.items():
        if key == "missing_fields":
            if (
                not isinstance(actual, list)
                or len(actual) > 32
                or any(
                    not isinstance(field, str)
                    or field not in SAFE_CLAIM_FIELD_NAMES
                    for field in actual
                )
            ):
                return None
            safe[key] = sorted(actual)
        elif key == "type":
            if not isinstance(actual, str) or actual not in SAFE_DIAGNOSTIC_TYPES:
                return None
            safe[key] = actual
        elif key in {"empty", "catalog_match", "duplicate", "recognized", "allowed"}:
            if type(actual) is not bool:
                return None
            safe[key] = actual
        elif key in {"length", "duplicate_count", "unexpected_field_count"}:
            if type(actual) is not int or actual < 0 or actual > 2_000_000:
                return None
            safe[key] = actual
    return safe


def _safe_claim_diagnostic(diagnostic):
    if not isinstance(diagnostic, dict) or set(diagnostic) != {
        "field",
        "violation",
        "expected",
        "actual",
    }:
        return None
    field = diagnostic["field"]
    violation = diagnostic["violation"]
    expected = diagnostic["expected"]
    if (
        not isinstance(field, str)
        or len(field) > 128
        or not CLAIM_DIAGNOSTIC_FIELDS.fullmatch(field)
        or not isinstance(violation, str)
        or violation not in CLAIM_DIAGNOSTIC_VIOLATIONS
    ):
        return None
    if isinstance(expected, str):
        if len(expected) > 160 or "\n" in expected or "\r" in expected:
            return None
        safe_expected = expected
    elif isinstance(expected, list):
        if (
            len(expected) > 32
            or any(
                not isinstance(value, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", value)
                for value in expected
            )
        ):
            return None
        safe_expected = expected
    else:
        return None
    safe_actual = _safe_claim_actual(diagnostic["actual"])
    if safe_actual is None:
        return None
    safe = {
        "field": field,
        "violation": violation,
        "expected": safe_expected,
        "actual": safe_actual,
    }
    if len(json.dumps(safe, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > MAX_AUDIT_DIAGNOSTIC_BYTES:
        return {
            "field": "response",
            "violation": "diagnostic_size_limit",
            "expected": "bounded diagnostic",
            "actual": "omitted",
        }
    return safe


def _safe_transport_diagnostic(diagnostic):
    if not isinstance(diagnostic, dict) or set(diagnostic) != {
        "exception_class",
        "stage",
        "reason_type",
        "errno",
        "duration_ms",
    }:
        return None
    exception_class = diagnostic["exception_class"]
    reason_type = diagnostic["reason_type"]
    stage = diagnostic["stage"]
    error_number = diagnostic["errno"]
    duration_ms = diagnostic["duration_ms"]
    if (
        not isinstance(exception_class, str)
        or not isinstance(reason_type, str)
        or not isinstance(stage, str)
        or stage not in SAFE_TRANSPORT_STAGES
        or type(error_number) not in (int, type(None))
        or (error_number is not None and not 0 <= error_number <= 2_147_483_647)
        or type(duration_ms) is not int
        or not 0 <= duration_ms <= 86_400_000
    ):
        return None
    return {
        "exception_class": (
            exception_class if exception_class in SAFE_TRANSPORT_TYPES else "other"
        ),
        "stage": stage,
        "reason_type": reason_type if reason_type in SAFE_TRANSPORT_TYPES else "other",
        "errno": error_number,
        "duration_ms": duration_ms,
    }


def _safe_error_diagnostic(error_code, diagnostic):
    if error_code == "invalid_model_claims":
        return _safe_claim_diagnostic(diagnostic)
    if isinstance(error_code, str) and error_code in TRANSPORT_ERROR_CODES:
        return _safe_transport_diagnostic(diagnostic)
    return None


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _audit(connection, actor, action, case_id, details=None, before=None, after=None):
    connection.execute(
        """
        INSERT INTO audit_log
            (occurred_at, actor, action, case_id, details_json,
             context_version_before, context_version_after)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            _now(),
            actor,
            action,
            case_id,
            json.dumps(details or {}, ensure_ascii=False, sort_keys=True),
            before,
            after,
        ),
    )


def record_action_error(connection, case_id, *, actor, error_code):
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        exists = connection.execute(
            "SELECT 1 FROM cases WHERE case_id = ?",
            (case_id,),
        ).fetchone()
        _audit(
            connection,
            actor,
            "ACTION_REJECTED",
            case_id if exists is not None else None,
            {"error_code": error_code},
        )


def _case(connection, case_id):
    row = connection.execute(
        "SELECT case_id, status, order_number, context_version FROM cases WHERE case_id = ?",
        (case_id,),
    ).fetchone()
    if row is None:
        raise WorkflowError("not_found", "Обращение не найдено.", 404)
    if row["status"] in TERMINAL_STATES:
        raise WorkflowError("case_closed", "Завершённое обращение нельзя изменить.", 409)
    return row


def _transition(connection, case_id, target, actor, reason, *, version_before=None, version_after=None):
    current = connection.execute(
        "SELECT status FROM cases WHERE case_id = ?",
        (case_id,),
    ).fetchone()
    if current is None:
        raise WorkflowError("not_found", "Обращение не найдено.", 404)
    old_status = current["status"]
    if old_status == target:
        return old_status
    if target not in ALLOWED_TRANSITIONS.get(old_status, set()):
        raise WorkflowError(
            "invalid_transition",
            f"Переход {old_status} → {target} запрещён.",
            409,
        )
    connection.execute("UPDATE cases SET status = ? WHERE case_id = ?", (target, case_id))
    _audit(
        connection,
        actor,
        "STATUS_CHANGED",
        case_id,
        {"from": old_status, "to": target, "reason": reason},
        version_before,
        version_after,
    )
    return target


def _current_version(connection, case_id):
    row = connection.execute(
        "SELECT context_version FROM cases WHERE case_id = ?",
        (case_id,),
    ).fetchone()
    return row["context_version"] if row is not None else None


def record_analysis_result(
    connection,
    *,
    case_id,
    context_version,
    model_response,
    actor="SYSTEM",
    created_at=None,
):
    """Persist an untrusted structured recommendation after deterministic validation.

    Called by an eventual AI provider adapter and directly by isolated tests.
    It does not expose a mock or fixture endpoint in the running application.
    """
    if not isinstance(model_response, dict):
        raise WorkflowError("invalid_model_response", "Ответ анализа должен быть JSON-объектом.")
    created_at = created_at or _now()
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        case = _case(connection, case_id)
        if case["context_version"] != context_version:
            raise WorkflowError("stale_context", "Контекст изменился; запустите анализ повторно.", 409)

        stored_response = copy.deepcopy(model_response)
        validation = validate_recommendation(
            connection,
            stored_response,
            expected_case_id=case_id,
            analyzed_context_version=context_version,
            checked_at=created_at,
        )
        model = stored_response.get("model_result")
        if not isinstance(model, dict):
            model = {}
        if (
            validation["status"] in {"PASS", "NEED_INFORMATION", "MANUAL_REVIEW_REQUIRED"}
            and validation["effective_route"] is not None
        ):
            questions = (
                build_customer_questions(model["missing_information"])
                if validation["effective_route"] == "NEED_MORE_INFORMATION"
                else []
            )
            model["questions_for_customer"] = questions
            model["customer_draft"] = (
                "Уточните, пожалуйста:\n" + "\n".join(questions)
                if questions
                else "Обращение принято к рассмотрению менеджером."
            )
            validation = validate_recommendation(
                connection,
                stored_response,
                expected_case_id=case_id,
                analyzed_context_version=context_version,
                checked_at=created_at,
            )
        run_id = f"RUN-{uuid.uuid4()}"
        run_status = validation["status"]
        connection.execute(
            """
            INSERT INTO analysis_runs
                (run_id, case_id, context_version, policy_version,
                 model_result_json, server_validation_json, status, error, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            (
                run_id,
                case_id,
                context_version,
                validation["policy_version"],
                json.dumps(stored_response, ensure_ascii=False, sort_keys=True),
                json.dumps(validation, ensure_ascii=False, sort_keys=True),
                run_status,
                created_at,
            ),
        )
        route_comparison = next(
            check for check in validation["checks"]
            if check["check"] == "ROUTE_COMPARISON"
        )
        reason_classification = next(
            (
                check for check in validation["checks"]
                if check["check"] == "REASON_CLASSIFICATION"
            ),
            None,
        )
        risk_applicability = next(
            (
                check for check in validation["checks"]
                if check["check"] == "RISK_APPLICABILITY"
            ),
            None,
        )
        audit_details = {
            "run_id": run_id,
            "context_version": context_version,
            "model_route": model.get("route"),
            "effective_route": validation["effective_route"],
            "validation_status": run_status,
            "route_comparison": route_comparison,
            "fact_keys": sorted(
                {
                    fact.get("key")
                    for fact in model.get("facts", [])
                    if isinstance(fact, dict) and isinstance(fact.get("key"), str)
                }
            ),
            "rule_ids": sorted(
                {
                    rule.get("rule_id")
                    for rule in model.get("applied_rules", [])
                    if isinstance(rule, dict) and isinstance(rule.get("rule_id"), str)
                }
            ),
        }
        if reason_classification is not None:
            audit_details["reason_classification"] = reason_classification
        if risk_applicability is not None:
            audit_details["risk_applicability"] = risk_applicability
        _audit(
            connection,
            actor,
            "ANALYSIS_COMPLETED",
            case_id,
            audit_details,
            context_version,
            context_version,
        )
        if run_status in {"PASS", "NEED_INFORMATION", "MANUAL_REVIEW_REQUIRED"}:
            target = {
                "RECOMMEND_APPROVE": "AWAITING_DECISION",
                "RECOMMEND_DENY": "AWAITING_DECISION",
                "NEED_MORE_INFORMATION": case["status"],
                "MANUAL_REVIEW": "UNDER_MANUAL_REVIEW",
                "DUPLICATE_OR_PROCESSED": "AWAITING_DECISION",
            }.get(validation["effective_route"])
            if target is not None:
                _transition(
                    connection,
                    case_id,
                    target,
                    actor,
                    "ANALYSIS_ROUTE",
                    version_before=context_version,
                    version_after=context_version,
                )
    return {
        "run_id": run_id,
        "model_result": stored_response.get("model_result"),
        "server_validation": validation,
    }


def record_analysis_error(
    connection,
    case_id,
    *,
    actor="MANAGER",
    error_code="provider_unavailable",
    diagnostic=None,
):
    """Record a safe analysis failure without persisting provider payloads or secrets."""
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        case = _case(connection, case_id)
        now = _now()
        run_id = f"RUN-{uuid.uuid4()}"
        connection.execute(
            """
            INSERT INTO analysis_runs
                (run_id, case_id, context_version, policy_version,
                 model_result_json, server_validation_json, status, error, created_at)
            VALUES (?, ?, ?, '2.4', NULL, NULL, 'ERROR', ?, ?)
            """,
            (run_id, case_id, case["context_version"], error_code, now),
        )
        audit_details = {
            "run_id": run_id,
            "context_version": case["context_version"],
            "error_code": error_code,
        }
        safe_diagnostic = _safe_error_diagnostic(error_code, diagnostic)
        if safe_diagnostic is not None:
            audit_details["safe_diagnostic"] = safe_diagnostic
        _audit(
            connection,
            actor,
            "ANALYSIS_FAILED",
            case_id,
            audit_details,
            case["context_version"],
            case["context_version"],
        )
    return run_id


def submit_decision(
    connection,
    *,
    case_id,
    analysis_run_id,
    selected_route,
    manager_id="MANAGER",
    reason=None,
):
    if not isinstance(selected_route, str) or selected_route not in ROUTE_TARGETS:
        raise WorkflowError("invalid_route", "Недопустимый выбранный маршрут.")
    if not isinstance(analysis_run_id, str) or not analysis_run_id.strip():
        raise WorkflowError("invalid_analysis_run", "Укажите корректный запуск анализа.")
    if not isinstance(manager_id, str) or not manager_id.strip():
        raise WorkflowError("invalid_actor", "Не определён менеджер.")
    if reason is not None and not isinstance(reason, str):
        raise WorkflowError("invalid_reason", "Причина должна быть текстом.")
    if reason is not None and len(reason.strip()) > 500:
        raise WorkflowError("reason_too_long", "Причина не должна превышать 500 символов.")

    with connection:
        connection.execute("BEGIN IMMEDIATE")
        case = _case(connection, case_id)
        if case["status"] != "AWAITING_DECISION" and not (
            selected_route == "NEED_MORE_INFORMATION"
            and case["status"] in {"OPEN", "UNDER_MANUAL_REVIEW"}
        ):
            raise WorkflowError("decision_not_ready", "Обращение не ожидает решения менеджера.", 409)
        run = connection.execute(
            """
            SELECT run_id, context_version, model_result_json, server_validation_json, status
            FROM analysis_runs
            WHERE run_id = ? AND case_id = ?
            """,
            (analysis_run_id, case_id),
        ).fetchone()
        if run is None:
            raise WorkflowError("analysis_not_found", "Запуск анализа не найден.", 404)
        if run["context_version"] != case["context_version"] or run["status"] == "STALE_CONTEXT":
            raise WorkflowError("stale_context", "Анализ устарел; подтвердить его нельзя.", 409)
        if run["model_result_json"] is None:
            raise WorkflowError("analysis_invalid", "Для этого запуска нет проверенной рекомендации.", 409)
        try:
            response = json.loads(run["model_result_json"])
            previous_validation = json.loads(run["server_validation_json"])
        except (TypeError, json.JSONDecodeError) as exc:
            raise WorkflowError("analysis_invalid", "Сохранённый результат анализа повреждён.", 409) from exc
        if previous_validation.get("status") not in {
            "PASS",
            "NEED_INFORMATION",
            "MANUAL_REVIEW_REQUIRED",
        }:
            raise WorkflowError("analysis_invalid", "Серверная проверка не допускает решение.", 409)

        model = response.get("model_result")
        if not isinstance(model, dict):
            raise WorkflowError("analysis_invalid", "Структура результата анализа недействительна.", 409)
        original_route = model.get("route")
        changed = original_route != selected_route
        if changed and (reason is None or not reason.strip()):
            raise WorkflowError(
                "reason_required",
                "Для изменения рекомендации обязательно укажите причину.",
            )
        candidate = json.loads(json.dumps(response, ensure_ascii=False))
        candidate["model_result"]["route"] = selected_route
        validation = validate_recommendation(
            connection,
            candidate,
            expected_case_id=case_id,
            analyzed_context_version=case["context_version"],
        )
        if validation["effective_route"] != selected_route or validation["status"] not in {
            "PASS",
            "NEED_INFORMATION",
            "MANUAL_REVIEW_REQUIRED",
        }:
            raise WorkflowError(
                "route_not_allowed",
                "Выбранный маршрут не прошёл повторную серверную проверку.",
                409,
            )
        if selected_route == "RECOMMEND_APPROVE" and validation["status"] != "PASS":
            raise WorkflowError("approval_blocked", "Одобрение заблокировано серверной проверкой.", 409)
        if selected_route == "RECOMMEND_DENY" and validation["status"] != "PASS":
            raise WorkflowError("denial_blocked", "Отказ не имеет подтверждённого основания.", 409)

        now = _now()
        decision_id = f"DEC-{uuid.uuid4()}"
        action = {
            "RECOMMEND_APPROVE": "CONFIRM_APPROVAL",
            "RECOMMEND_DENY": "CONFIRM_DENIAL",
            "NEED_MORE_INFORMATION": "REQUEST_INFORMATION",
            "MANUAL_REVIEW": "ROUTE_TO_MANUAL_REVIEW",
            "DUPLICATE_OR_PROCESSED": "CONFIRM_DUPLICATE",
        }[selected_route]
        connection.execute(
            """
            INSERT INTO manager_decisions
                (decision_id, case_id, manager_id, action, original_route,
                 selected_route, reason, context_version, created_at, analysis_run_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                decision_id,
                case_id,
                manager_id,
                action,
                original_route,
                selected_route,
                reason.strip() if reason else None,
                case["context_version"],
                now,
                analysis_run_id,
            ),
        )

        target = ROUTE_TARGETS[selected_route]
        if selected_route == "RECOMMEND_APPROVE":
            authorization_id = f"AUTH-{uuid.uuid4()}"
            connection.execute(
                "INSERT INTO return_authorizations (authorization_id, case_id, created_at) VALUES (?, ?, ?)",
                (authorization_id, case_id, now),
            )
            order_items = {
                row["line_id"]: row
                for row in connection.execute(
                    "SELECT line_id FROM order_items WHERE order_number = ?",
                    (case["order_number"],),
                ).fetchall()
            }
            for item in model["items"]:
                if item["line_id"] not in order_items:
                    raise WorkflowError("item_not_found", "Позиция разрешения не принадлежит заказу.", 409)
                connection.execute(
                    """
                    INSERT INTO return_authorization_items
                        (authorization_id, order_number, line_id, reason_code, reason_key)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        authorization_id,
                        case["order_number"],
                        item["line_id"],
                        item["reason_code"],
                        normalize_reason_key(item["reason_code"], item["reason_detail"]),
                    ),
                )
            _audit(
                connection,
                manager_id,
                "RETURN_AUTHORIZATION_CREATED",
                case_id,
                {
                    "authorization_id": authorization_id,
                    "line_ids": [item["line_id"] for item in model["items"]],
                    "analysis_run_id": analysis_run_id,
                },
                case["context_version"],
                case["context_version"],
            )
        elif selected_route == "NEED_MORE_INFORMATION":
            questions = model.get("questions_for_customer")
            if not isinstance(questions, list) or not questions:
                raise WorkflowError("questions_missing", "В проверенном результате нет вопросов клиенту.", 409)
            for question in questions:
                connection.execute(
                    """
                    INSERT INTO case_messages
                        (case_id, author_role, body, created_at, source)
                    VALUES (?, 'MANAGER', ?, ?, 'MANAGER_DIALOG')
                    """,
                    (case_id, question, now),
                )
            _audit(
                connection,
                manager_id,
                "CUSTOMER_QUESTIONS_PUBLISHED",
                case_id,
                {"question_count": len(questions), "analysis_run_id": analysis_run_id},
                case["context_version"],
                case["context_version"],
            )

        _transition(
            connection,
            case_id,
            target,
            manager_id,
            action,
            version_before=case["context_version"],
            version_after=case["context_version"],
        )
        _audit(
            connection,
            manager_id,
            "MANAGER_DECISION",
            case_id,
            {
                "decision_id": decision_id,
                "analysis_run_id": analysis_run_id,
                "original_route": original_route,
                "selected_route": selected_route,
                "effective_route": validation["effective_route"],
                "validation_status": validation["status"],
                "analysis_route_comparison": next(
                    (
                        check["result"]
                        for check in previous_validation.get("checks", [])
                        if check.get("check") == "ROUTE_COMPARISON"
                    ),
                    "NOT_RUN",
                ),
                "reason_provided": bool(reason and reason.strip()),
            },
            case["context_version"],
            case["context_version"],
        )
    return {
        "decision_id": decision_id,
        "status": target,
        "selected_route": selected_route,
        "authorization_id": authorization_id if selected_route == "RECOMMEND_APPROVE" else None,
    }


def add_customer_message(connection, *, case_id, body, actor="CUSTOMER"):
    if not isinstance(body, str) or not body.strip():
        raise WorkflowError("message_required", "Введите ответ.", 400)
    body = body.strip()
    if len(body) > 10000:
        raise WorkflowError("message_too_long", "Ответ не должен превышать 10 000 символов.", 400)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        case = connection.execute(
            "SELECT status, context_version FROM cases WHERE case_id = ?",
            (case_id,),
        ).fetchone()
        if case is None:
            raise WorkflowError("not_found", "Обращение не найдено.", 404)
        if case["status"] != "AWAITING_INFORMATION":
            raise WorkflowError("information_not_requested", "Сейчас ответ не ожидается.", 409)
        before = case["context_version"]
        now = _now()
        connection.execute(
            """
            INSERT INTO case_messages
                (case_id, author_role, body, created_at, source)
            VALUES (?, 'CUSTOMER', ?, ?, 'CLIENT_PAGE')
            """,
            (case_id, body, now),
        )
        after = before + 1
        connection.execute(
            "UPDATE cases SET context_version = ? WHERE case_id = ?",
            (after, case_id),
        )
        connection.execute(
            "UPDATE analysis_runs SET status = 'STALE_CONTEXT' "
            "WHERE case_id = ? AND context_version < ? AND status <> 'ERROR'",
            (case_id, after),
        )
        _transition(
            connection,
            case_id,
            "OPEN",
            actor,
            "CUSTOMER_INFORMATION_RECEIVED",
            version_before=before,
            version_after=after,
        )
        _audit(
            connection,
            actor,
            "CUSTOMER_MESSAGE_ADDED",
            case_id,
            {"message_length": len(body)},
            before,
            after,
        )
    return {"status": "OPEN", "context_version": after}


def correct_fact(
    connection,
    *,
    case_id,
    item_line_id,
    fact_key,
    value,
    reason,
    manager_id="MANAGER",
):
    if not isinstance(reason, str) or not reason.strip():
        raise WorkflowError("reason_required", "Укажите причину исправления факта.", 400)
    if len(reason.strip()) > 500:
        raise WorkflowError("reason_too_long", "Причина не должна превышать 500 символов.", 400)
    if not isinstance(fact_key, str) or not isinstance(value, str):
        raise WorkflowError("invalid_fact", "Некорректный ключ или значение факта.")
    if not isinstance(item_line_id, str) or not item_line_id.strip():
        raise WorkflowError("invalid_item", "Укажите товарную позицию.")
    if len(reason.strip()) > 500:
        raise WorkflowError("reason_too_long", "Причина не должна превышать 500 символов.", 400)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        case = _case(connection, case_id)
        if case["order_number"] is None:
            raise WorkflowError("order_missing", "У обращения нет связанного заказа.", 409)
        item = connection.execute(
            """
            SELECT category FROM order_items
            WHERE order_number = ? AND line_id = ?
            """,
            (case["order_number"], item_line_id),
        ).fetchone()
        if item is None:
            raise WorkflowError("item_not_found", "Товарная позиция не принадлежит заказу.", 400)
        allowed = FACT_KEYS_BY_CATEGORY.get(item["category"], set())
        if fact_key not in allowed:
            raise WorkflowError("fact_not_applicable", "Ключ факта неприменим к категории товара.")
        if fact_key in ENUM_FACTS_BY_CATEGORY[item["category"]]:
            if value not in {"YES", "NO", "UNKNOWN"}:
                raise WorkflowError("invalid_fact_value", "Для этого факта допустимы YES, NO или UNKNOWN.")
            value_type = "ENUM"
        else:
            if not value.strip():
                raise WorkflowError("invalid_fact_value", "Текстовый факт не может быть пустым.")
            value_type = "STRING"

        current = connection.execute(
            """
            SELECT id, item_line_id, value, value_type
            FROM case_facts
            WHERE case_id = ? AND item_line_id = ? AND fact_key = ? AND is_current = 1
            """,
            (case_id, item_line_id, fact_key),
        ).fetchone()
        if current is not None and current["value"] == value:
            raise WorkflowError("fact_unchanged", "Новое значение совпадает с текущим.", 409)
        previous_analyzed_value = None
        if current is None:
            previous_run = connection.execute(
                """
                SELECT model_result_json
                FROM analysis_runs
                WHERE case_id = ? AND model_result_json IS NOT NULL
                ORDER BY created_at DESC, run_id DESC
                LIMIT 1
                """,
                (case_id,),
            ).fetchone()
            if previous_run is not None:
                try:
                    prior_model = json.loads(previous_run["model_result_json"]).get("model_result", {})
                    previous_fact = next(
                        (
                            fact
                            for fact in prior_model.get("facts", [])
                            if fact.get("item_line_id") == item_line_id
                            and fact.get("key") == fact_key
                        ),
                        None,
                    )
                    if previous_fact is not None:
                        previous_analyzed_value = previous_fact.get("value")
                except (TypeError, AttributeError, json.JSONDecodeError):
                    previous_analyzed_value = None
        before = case["context_version"]
        now = _now()
        if current is not None:
            connection.execute("UPDATE case_facts SET is_current = 0 WHERE id = ?", (current["id"],))
        cursor = connection.execute(
            """
            INSERT INTO case_facts
                (case_id, item_line_id, fact_key, value_type, value,
                 source_kind, source_ref, source_field, source_quote, is_current, created_at)
            VALUES (?, ?, ?, ?, ?, 'MANAGER_CORRECTION', ?, 'reason', ?, 1, ?)
            """,
            (case_id, item_line_id, fact_key, value_type, value, manager_id, reason.strip(), now),
        )
        after = before + 1
        if current is not None:
            connection.execute(
                """
                INSERT INTO case_fact_history
                    (case_id, fact_id, old_item_line_id, new_item_line_id,
                     old_value, new_value, changed_by, changed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    case_id,
                    current["id"],
                    current["item_line_id"],
                    item_line_id,
                    current["value"],
                    value,
                    manager_id,
                    now,
                ),
            )
        elif previous_analyzed_value is not None:
            connection.execute(
                """
                INSERT INTO case_fact_history
                    (case_id, fact_id, old_item_line_id, new_item_line_id,
                     old_value, new_value, changed_by, changed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    case_id,
                    cursor.lastrowid,
                    item_line_id,
                    item_line_id,
                    previous_analyzed_value,
                    value,
                    manager_id,
                    now,
                ),
            )
        connection.execute(
            "UPDATE cases SET context_version = ? WHERE case_id = ?",
            (after, case_id),
        )
        connection.execute(
            "UPDATE analysis_runs SET status = 'STALE_CONTEXT' "
            "WHERE case_id = ? AND context_version < ? AND status <> 'ERROR'",
            (case_id, after),
        )
        _audit(
            connection,
            manager_id,
            "FACT_CORRECTED",
            case_id,
            {
                "fact_id": cursor.lastrowid,
                "item_line_id": item_line_id,
                "fact_key": fact_key,
                "old_value": current["value"] if current else None,
                "new_value": value,
                "reason_provided": True,
            },
            before,
            after,
        )
        _transition(
            connection,
            case_id,
            "OPEN",
            manager_id,
            "FACT_CORRECTED",
            version_before=before,
            version_after=after,
        )
    return {"status": "OPEN", "context_version": after, "fact_id": cursor.lastrowid}
