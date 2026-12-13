from ai_client import AIClientError
from validator import (
    ALL_FACT_KEYS,
    CATEGORY_RULE,
    FACT_CATEGORIES,
    REASON_CODES,
    RISK_TYPES,
    ROUTES,
    STANDARD_CATEGORIES,
    build_history_summary,
    build_missing_information,
    build_customer_questions,
)


ITEM_CLAIM_FIELDS = {
    "line_id",
    "candidate_line_ids",
    "reason_code",
    "reason_detail",
    "reason_excerpt_id",
    "relevance",
}
FACT_CLAIM_FIELDS = {"item_line_id", "key", "value", "excerpt_id"}
RISK_CLAIM_FIELDS = {"type", "description", "item_line_id", "fact_keys"}
COMPACT_RESPONSE_FIELDS = {
    "proposed_route",
    "item_claims",
    "fact_claims",
    "risk_claims",
}

def _invalid_claims(field, violation, expected, actual):
    return AIClientError(
        "invalid_model_claims",
        502,
        diagnostic={
            "field": field,
            "violation": violation,
            "expected": expected,
            "actual": actual,
        },
    )


def _type_name(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    return "unsupported"


def _require_exact_object(value, fields, field):
    expected = sorted(fields)
    if not isinstance(value, dict):
        raise _invalid_claims(field, "wrong_type", "object", _type_name(value))
    missing = fields - set(value)
    extra_count = len(set(value) - fields)
    if missing or extra_count:
        raise _invalid_claims(
            field,
            "field_set_mismatch",
            expected,
            {
                "missing_fields": sorted(missing),
                "unexpected_field_count": extra_count,
            },
        )


def _require_nullable_string(value, field):
    if value is None:
        return
    if not isinstance(value, str):
        raise _invalid_claims(
            field,
            "wrong_type",
            "non-empty string or null",
            _type_name(value),
        )
    if not value.strip():
        raise _invalid_claims(
            field,
            "empty_string",
            "non-empty string or null",
            {"type": "string", "empty": True},
        )


def _resolve_excerpt(excerpt_id, excerpt_catalog, *, required, field):
    if excerpt_id is None:
        if required:
            raise _invalid_claims(
                field,
                "required_excerpt_missing",
                "registered citable_excerpt_id",
                "null",
            )
        return None
    if not isinstance(excerpt_id, str):
        raise _invalid_claims(
            field,
            "wrong_type",
            "registered non-empty citable_excerpt_id or null when unknown",
            _type_name(excerpt_id),
        )
    if not excerpt_id.strip():
        raise _invalid_claims(
            field,
            "empty_excerpt_id",
            "registered non-empty citable_excerpt_id or null when unknown",
            {"type": "string", "empty": True},
        )
    excerpt = excerpt_catalog.get(excerpt_id)
    if not isinstance(excerpt, dict):
        raise _invalid_claims(
            field,
            "unknown_excerpt_id",
            "ID present in the prepared citable excerpt catalog",
            {"type": "string", "catalog_match": False, "length": len(excerpt_id)},
        )
    return {
        "kind": "CUSTOMER_MESSAGE",
        "ref": excerpt["ref"],
        "field": "body",
        "quote": excerpt["quote"],
    }


def _build_applied_rules(connection, case_id, items, facts, risks):
    case = connection.execute(
        "SELECT order_number FROM cases WHERE case_id = ?",
        (case_id,),
    ).fetchone()
    order_items = {}
    if case is not None and case["order_number"] is not None:
        order_items = {
            row["line_id"]: row
            for row in connection.execute(
                """
                SELECT line_id, category, price_rub
                FROM order_items
                WHERE order_number = ?
                """,
                (case["order_number"],),
            ).fetchall()
        }

    applied = []

    def add(rule_id, fact_keys=()):
        applied.append(
            {
                "rule_id": rule_id,
                "fact_keys": sorted(set(fact_keys)),
                "rationale": "Проверка применимости выполняется сервером.",
            }
        )

    categories = {
        order_items[item["line_id"]]["category"]
        for item in items
        if item["line_id"] in order_items
    }
    for category in sorted(categories):
        rule_id = CATEGORY_RULE[category]
        relevant_keys = [
            fact["key"]
            for fact in facts
            if (
                category in FACT_CATEGORIES.get(fact["key"], set())
                or fact["key"] == "condition_description"
            )
            and fact["item_line_id"] in {
                item["line_id"]
                for item in items
                if item["line_id"] in order_items
                and order_items[item["line_id"]]["category"] == category
            }
        ]
        add(rule_id, relevant_keys)

    eligible_for_deadline = any(
        item["category"] in STANDARD_CATEGORIES
        or (
            item["category"] == "HIGH_VALUE_ELECTRONICS"
            and item["price_rub"] < 30000
            and not any(
                fact["item_line_id"] == line_id
                and fact["key"] == "item_damaged"
                and fact["value"] == "YES"
                for fact in facts
            )
        )
        for line_id, item in order_items.items()
        if any(claim["line_id"] == line_id for claim in items)
    )
    if eligible_for_deadline:
        add("P-1")
    add("P-2", (fact["key"] for fact in facts))
    add("P-3")
    add("P-4")
    if any(risk["type"] == "OUT_OF_SCOPE_REQUEST" for risk in risks):
        add("P-5")
    if risks:
        add("P-6")
    return applied


def assemble_full_response(connection, context, compact_response, excerpt_catalog):
    _require_exact_object(
        compact_response,
        COMPACT_RESPONSE_FIELDS,
        "response",
    )
    proposed_route = compact_response["proposed_route"]
    item_claims = compact_response["item_claims"]
    fact_claims = compact_response["fact_claims"]
    risk_claims = compact_response["risk_claims"]
    if not isinstance(proposed_route, str) or proposed_route not in ROUTES:
        actual = (
            {"type": "string", "allowed": False}
            if isinstance(proposed_route, str)
            else _type_name(proposed_route)
        )
        raise _invalid_claims(
            "proposed_route",
            "unsupported_route",
            sorted(ROUTES),
            actual,
        )
    if not all(isinstance(value, list) for value in (item_claims, fact_claims, risk_claims)):
        for field, value in (
            ("item_claims", item_claims),
            ("fact_claims", fact_claims),
            ("risk_claims", risk_claims),
        ):
            if not isinstance(value, list):
                raise _invalid_claims(field, "wrong_type", "array", _type_name(value))

    case = connection.execute(
        """
        SELECT case_id, order_number
        FROM cases
        WHERE case_id = ?
        """,
        (context["case_id"],),
    ).fetchone()
    if case is None:
        raise _invalid_claims(
            "case_lookup",
            "not_found",
            "existing case in SQLite",
            "not_found",
        )
    order_items = {}
    if case["order_number"] is not None:
        order_items = {
            row["line_id"]: row
            for row in connection.execute(
                """
                SELECT line_id, sku, category, price_rub
                FROM order_items
                WHERE order_number = ?
                """,
                (case["order_number"],),
            ).fetchall()
        }

    items = []
    seen_lines = set()
    for index, claim in enumerate(item_claims):
        path = f"item_claims[{index}]"
        _require_exact_object(claim, ITEM_CLAIM_FIELDS, path)
        line_id = claim["line_id"]
        candidates = claim["candidate_line_ids"]
        _require_nullable_string(line_id, f"{path}.line_id")
        if not isinstance(candidates, list):
            raise _invalid_claims(
                f"{path}.candidate_line_ids",
                "wrong_type",
                "array of non-empty strings",
                _type_name(candidates),
            )
        for candidate_index, candidate in enumerate(candidates):
            if not isinstance(candidate, str) or not candidate.strip():
                actual = (
                    {"type": "string", "empty": True}
                    if isinstance(candidate, str)
                    else _type_name(candidate)
                )
                raise _invalid_claims(
                    f"{path}.candidate_line_ids[{candidate_index}]",
                    "invalid_candidate_id",
                    "non-empty string",
                    actual,
                )
        if len(set(candidates)) != len(candidates):
            raise _invalid_claims(
                f"{path}.candidate_line_ids",
                "duplicate_candidate_ids",
                "unique order item IDs",
                {"type": "array", "duplicate_count": len(candidates) - len(set(candidates))},
            )
        if line_id is not None:
            if line_id in seen_lines:
                raise _invalid_claims(
                    f"{path}.line_id",
                    "duplicate_item_claim",
                    "one claim per selected order item",
                    {"type": "string", "duplicate": True},
                )
            seen_lines.add(line_id)
        if (
            not isinstance(claim["reason_code"], str)
            or claim["reason_code"] not in REASON_CODES
        ):
            actual = (
                {"type": "string", "recognized": False}
                if isinstance(claim["reason_code"], str)
                else _type_name(claim["reason_code"])
            )
            raise _invalid_claims(
                f"{path}.reason_code",
                "unsupported_reason_code",
                sorted(REASON_CODES),
                actual,
            )
        _require_nullable_string(claim["reason_detail"], f"{path}.reason_detail")
        if not isinstance(claim["relevance"], str):
            raise _invalid_claims(
                f"{path}.relevance",
                "wrong_type",
                "string",
                _type_name(claim["relevance"]),
            )
        reason_source = _resolve_excerpt(
            claim["reason_excerpt_id"],
            excerpt_catalog,
            required=claim["reason_code"] != "UNKNOWN",
            field=f"{path}.reason_excerpt_id",
        )
        order_item = order_items.get(line_id)
        items.append(
            {
                "line_id": line_id,
                "candidate_line_ids": candidates,
                "sku": order_item["sku"] if order_item is not None else None,
                "reason_code": claim["reason_code"],
                "reason_detail": claim["reason_detail"],
                "reason_source": reason_source,
                "relevance": claim["relevance"],
            }
        )

    facts = []
    for index, claim in enumerate(fact_claims):
        path = f"fact_claims[{index}]"
        _require_exact_object(claim, FACT_CLAIM_FIELDS, path)
        _require_nullable_string(claim["item_line_id"], f"{path}.item_line_id")
        if not isinstance(claim["key"], str) or claim["key"] not in ALL_FACT_KEYS:
            actual = (
                {"type": "string", "recognized": False}
                if isinstance(claim["key"], str)
                else _type_name(claim["key"])
            )
            raise _invalid_claims(
                f"{path}.key",
                "unsupported_fact_key",
                sorted(ALL_FACT_KEYS),
                actual,
            )
        value = claim["value"]
        if value is not None and not isinstance(value, str):
            raise _invalid_claims(
                f"{path}.value",
                "wrong_type",
                "string or null",
                _type_name(value),
            )
        source = _resolve_excerpt(
            claim["excerpt_id"],
            excerpt_catalog,
            required=value not in (None, "UNKNOWN"),
            field=f"{path}.excerpt_id",
        )
        facts.append(
            {
                "item_line_id": claim["item_line_id"],
                "key": claim["key"],
                "value": value,
                "source": source,
            }
        )

    risks = []
    for index, claim in enumerate(risk_claims):
        path = f"risk_claims[{index}]"
        _require_exact_object(claim, RISK_CLAIM_FIELDS, path)
        if not isinstance(claim["type"], str) or claim["type"] not in RISK_TYPES:
            actual = (
                {"type": "string", "recognized": False}
                if isinstance(claim["type"], str)
                else _type_name(claim["type"])
            )
            raise _invalid_claims(
                f"{path}.type",
                "unsupported_risk_type",
                sorted(RISK_TYPES),
                actual,
            )
        if not isinstance(claim["description"], str) or not claim["description"].strip():
            actual = (
                {"type": "string", "empty": True}
                if isinstance(claim["description"], str)
                else _type_name(claim["description"])
            )
            raise _invalid_claims(
                f"{path}.description",
                "invalid_description",
                "non-empty string",
                actual,
            )
        _require_nullable_string(claim["item_line_id"], f"{path}.item_line_id")
        if not isinstance(claim["fact_keys"], list):
            raise _invalid_claims(
                f"{path}.fact_keys",
                "wrong_type",
                "array of supported fact keys",
                _type_name(claim["fact_keys"]),
            )
        for fact_index, key in enumerate(claim["fact_keys"]):
            if not isinstance(key, str) or key not in ALL_FACT_KEYS:
                actual = (
                    {"type": "string", "recognized": False}
                    if isinstance(key, str)
                    else _type_name(key)
                )
                raise _invalid_claims(
                    f"{path}.fact_keys[{fact_index}]",
                    "unsupported_fact_key",
                    sorted(ALL_FACT_KEYS),
                    actual,
                )
        risks.append(dict(claim))

    valid_item_refs = all(
        item["line_id"] is None or item["line_id"] in order_items
        for item in items
    )
    if valid_item_refs:
        missing_information = build_missing_information(
            connection,
            case["case_id"],
            items,
            facts,
        )
    else:
        missing_information = []
    questions = (
        build_customer_questions(missing_information)
        if proposed_route == "NEED_MORE_INFORMATION"
        else []
    )

    full_model_result = {
        "case_id": case["case_id"],
        "items": items,
        "facts": facts,
        "route": proposed_route,
        "applied_rules": _build_applied_rules(
            connection,
            case["case_id"],
            items,
            facts,
            risks,
        ),
        "history_analysis": build_history_summary(
            connection,
            case["case_id"],
            items,
        ),
        "missing_information": missing_information,
        "questions_for_customer": questions,
        "risks": risks,
        "route_rationale": (
            f"Модель предложила маршрут {proposed_route}; допустимость независимо "
            "проверяется сервером по фактам, истории и правилам."
        ),
        "customer_draft": (
            "Уточните, пожалуйста:\n" + "\n".join(questions)
            if questions
            else "Обращение принято к рассмотрению менеджером."
        ),
        "manager_note": (
            "Сверьте источники фактов и серверные проверки. Окончательное решение "
            "принимает менеджер."
        ),
    }
    return {"model_result": full_model_result}
