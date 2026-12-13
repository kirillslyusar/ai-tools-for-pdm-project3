import json
import re
import sqlite3
import unicodedata
import uuid
from datetime import date, datetime, timezone
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
POLICY_PATH = BASE_DIR / "policy" / "return-policy.md"

ROUTES = {
    "RECOMMEND_APPROVE",
    "RECOMMEND_DENY",
    "NEED_MORE_INFORMATION",
    "MANUAL_REVIEW",
    "DUPLICATE_OR_PROCESSED",
}
STATUSES = {
    "PASS",
    "REJECTED",
    "NEED_INFORMATION",
    "MANUAL_REVIEW_REQUIRED",
    "STALE_CONTEXT",
}
REASON_CODES = {"NOT_SUITABLE", "DAMAGE", "MALFUNCTION", "OTHER", "UNKNOWN"}
QUESTION_TEXT = {
    "order_number": "Уточните, пожалуйста, номер заказа.",
    "item_line_id": "Уточните, пожалуйста, о каком товаре из заказа идет речь.",
    "reason_code": "Уточните, пожалуйста, причину возврата.",
    "condition_description": "Опишите, пожалуйста, состояние товара.",
    "worn_outside_tryon": "Носили ли вещь вне примерки?",
    "tags_on_item": "Сохранены ли бирки на товаре?",
    "set_complete": "Сохранена ли комплектность товара?",
    "package_opened": "Вскрывалась ли упаковка?",
    "connected_to_personal_device": "Подключали ли товар к персональному устройству?",
    "used_as_intended": "Использовали ли товар по назначению?",
    "item_damaged": "Есть ли повреждения товара?",
    "installation_traces": "Есть ли следы установки?",
    "brief_assembly_or_test": "Собирали или проверяли товар?",
    "turned_on_after_delivery": "Включали ли товар после доставки?",
    "protective_elements_intact": "Сохранены ли защитные элементы товара?",
    "connected_to_phone": "Подключали ли устройство к телефону?",
    "account_created": "Создавали ли учетную запись на устройстве?",
    "user_data_added": "Добавляли ли пользовательские данные на устройство?",
    "wear_traces": "Есть ли следы носки или использования?",
    "damage_description": "Опишите, пожалуйста, повреждение.",
}
REASON_CODE_TERMS = {
    "NOT_SUITABLE": (
        "не подош",
        "не подойд",
        "не устро",
        "не понрав",
        "натир",
        "слишком",
        "размер",
        "цвет",
    ),
    "DAMAGE": ("поврежд", "царап", "скол", "трещин", "потёрт"),
    "MALFUNCTION": (
        "не работает",
        "не включ",
        "не запуска",
        "не гре",
        "не нагрева",
        "неисправ",
        "отказ",
    ),
}
HISTORICAL_REASON_CODE_MAP = {
    "ITEM_DOES_NOT_WORK": "MALFUNCTION",
    "ITEM_DOES_NOT_HEAT": "MALFUNCTION",
    "DAMAGED_BOWL": "DAMAGE",
}
CATEGORIES = {
    "APPAREL",
    "PERSONAL_ELECTRONICS",
    "HOME_GOODS",
    "HIGH_VALUE_ELECTRONICS",
    "KITCHEN_APPLIANCES",
    "WEARABLE_ELECTRONICS",
}
STANDARD_CATEGORIES = {
    "APPAREL",
    "PERSONAL_ELECTRONICS",
    "HOME_GOODS",
    "KITCHEN_APPLIANCES",
    "WEARABLE_ELECTRONICS",
}

COMMON_FACTS = {"condition_description"}
ENUM_FACTS_BY_CATEGORY = {
    "APPAREL": {"worn_outside_tryon", "tags_on_item", "set_complete"},
    "PERSONAL_ELECTRONICS": {
        "package_opened",
        "connected_to_personal_device",
        "used_as_intended",
        "item_damaged",
    },
    "HOME_GOODS": {
        "item_damaged",
        "installation_traces",
        "set_complete",
        "brief_assembly_or_test",
    },
    "HIGH_VALUE_ELECTRONICS": {"item_damaged", "turned_on_after_delivery"},
    "KITCHEN_APPLIANCES": {
        "item_damaged",
        "set_complete",
        "turned_on_after_delivery",
    },
    "WEARABLE_ELECTRONICS": {
        "set_complete",
        "protective_elements_intact",
        "connected_to_phone",
        "account_created",
        "user_data_added",
        "wear_traces",
    },
}
STRING_FACTS_BY_CATEGORY = {
    "HIGH_VALUE_ELECTRONICS": {"damage_description"},
}
ALL_FACT_KEYS = COMMON_FACTS.union(
    *(keys for keys in ENUM_FACTS_BY_CATEGORY.values()),
    *(keys for keys in STRING_FACTS_BY_CATEGORY.values()),
)
FACT_CATEGORIES = {}
for _category, _keys in ENUM_FACTS_BY_CATEGORY.items():
    for _key in _keys:
        FACT_CATEGORIES.setdefault(_key, set()).add(_category)
for _category, _keys in STRING_FACTS_BY_CATEGORY.items():
    for _key in _keys:
        FACT_CATEGORIES.setdefault(_key, set()).add(_category)

REQUIRED_FACTS_BY_CATEGORY = {
    "APPAREL": {
        "condition_description",
        "worn_outside_tryon",
        "tags_on_item",
        "set_complete",
    },
    "PERSONAL_ELECTRONICS": {
        "condition_description",
        "package_opened",
        "connected_to_personal_device",
        "used_as_intended",
    },
    "HOME_GOODS": {
        "condition_description",
        "item_damaged",
        "installation_traces",
        "set_complete",
    },
    "HIGH_VALUE_ELECTRONICS": {"condition_description", "item_damaged"},
    "KITCHEN_APPLIANCES": {"condition_description", "item_damaged", "set_complete"},
    "WEARABLE_ELECTRONICS": {
        "condition_description",
        "set_complete",
        "protective_elements_intact",
        "connected_to_phone",
        "account_created",
        "user_data_added",
        "wear_traces",
    },
}

RULE_IDS = {f"P-{number}" for number in range(1, 7)} | {
    f"C-{number}" for number in range(1, 7)
}
CATEGORY_RULE = {
    "APPAREL": "C-1",
    "PERSONAL_ELECTRONICS": "C-2",
    "HOME_GOODS": "C-3",
    "HIGH_VALUE_ELECTRONICS": "C-4",
    "KITCHEN_APPLIANCES": "C-5",
    "WEARABLE_ELECTRONICS": "C-6",
}
RULE_CATEGORY = {rule: category for category, rule in CATEGORY_RULE.items()}
PROCESSED_HISTORY_STATUSES = {
    "RETURN_AUTHORIZED",
    "RETURN_DENIED",
    "CLOSED_DUPLICATE",
}
TERMINAL_CASE_STATUSES = {
    "RETURN_AUTHORIZED",
    "RETURN_DENIED",
    "CLOSED_DUPLICATE",
}
RISK_TYPES = {
    "CONFLICTING_FACTS",
    "DAMAGE",
    "HIGH_VALUE",
    "POSSIBLE_DUPLICATE",
    "OUT_OF_SCOPE_REQUEST",
    "INSTRUCTION_INJECTION",
    "UNCERTAIN_ITEM",
    "OTHER",
}
CLIENT_DRAFT_FORBIDDEN = (
    "return has been approved",
    "return was denied",
    "authorization has been created",
    "возврат одобрен",
    "возврат подтверждён",
    "возврат отклонён",
    "разрешение на возврат создано",
    "внутренняя рекомендация",
    "менеджерская заметка",
    "server_validation",
    "manager_note",
)
OBVIOUS_OPPOSITE_PHRASES = {
    ("worn_outside_tryon", "YES"): (
        "не носил вне примерки",
        "вне примерки не носил",
        "только примерял",
    ),
    ("worn_outside_tryon", "NO"): ("носил вне примерки",),
    ("tags_on_item", "YES"): ("ярлыки сняты", "снял ярлыки", "без ярлыков"),
    ("tags_on_item", "NO"): ("ярлыки на месте", "ярлыки сохранены"),
    ("set_complete", "YES"): ("комплект неполный", "не хватает комплект", "потерял часть комплекта"),
    ("set_complete", "NO"): ("комплект полный", "все части на месте"),
    ("package_opened", "YES"): ("не открывал упаковку", "не вскрывал упаковку"),
    ("package_opened", "NO"): ("открыл коробку", "вскрыл упаковку"),
    ("connected_to_personal_device", "YES"): ("не подключал к личному", "не подключал к телефону"),
    ("connected_to_personal_device", "NO"): ("подключил к личному устройству", "подключил к телефону"),
    ("used_as_intended", "YES"): ("не использовал по назначению", "не пользовался устройством"),
    ("used_as_intended", "NO"): ("использовал по назначению", "пользовался устройством"),
    ("item_damaged", "YES"): ("повреждений нет", "без повреждений", "царапин нет", "трещин нет"),
    ("item_damaged", "NO"): ("есть повреждение", "есть царапина", "есть трещина", "есть скол"),
    ("installation_traces", "YES"): ("следов установки нет", "не устанавливал", "не монтировал"),
    ("installation_traces", "NO"): ("есть следы установки", "установил товар", "смонтировал товар"),
    ("turned_on_after_delivery", "YES"): ("не включал после доставки", "после доставки не включал"),
    ("turned_on_after_delivery", "NO"): ("включал после доставки", "после доставки включал"),
    ("protective_elements_intact", "YES"): ("защитные элементы повреждены", "плёнка снята"),
    ("protective_elements_intact", "NO"): ("защитные элементы сохранены", "защитная плёнка на месте"),
    ("connected_to_phone", "YES"): ("не подключал к телефону",),
    ("connected_to_phone", "NO"): ("подключил к телефону",),
    ("account_created", "YES"): ("не создавал учётную запись", "аккаунт не создавал"),
    ("account_created", "NO"): ("создал учётную запись", "создал аккаунт"),
    ("user_data_added", "YES"): ("не добавлял пользовательские данные", "данные не добавлял"),
    ("user_data_added", "NO"): ("добавил пользовательские данные", "добавил данные"),
    ("wear_traces", "YES"): ("следов носки нет", "не носил устройство"),
    ("wear_traces", "NO"): ("есть следы носки", "носил устройство"),
}


class ContractError(ValueError):
    """Raised when a model response violates the agreed JSON contract."""


def _policy_version():
    content = POLICY_PATH.read_text(encoding="utf-8")
    match = re.search(r"^Версия\s+([0-9.]+)\s+действует", content, re.MULTILINE)
    if match is None:
        raise RuntimeError(f"Could not read policy version from {POLICY_PATH}.")
    return match.group(1)


def _object(value, keys, path):
    if not isinstance(value, dict):
        raise ContractError(f"{path} must be an object.")
    if set(value) != set(keys):
        missing = sorted(set(keys) - set(value))
        extra = sorted(set(value) - set(keys))
        details = []
        if missing:
            details.append(f"missing fields: {', '.join(missing)}")
        if extra:
            details.append(f"unexpected fields: {', '.join(extra)}")
        raise ContractError(f"{path}: {'; '.join(details)}.")
    return value


def _string(value, path, allow_empty=False):
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ContractError(f"{path} must be a non-empty string.")


def _nullable_string(value, path):
    if value is not None:
        _string(value, path)


def _array(value, path):
    if not isinstance(value, list):
        raise ContractError(f"{path} must be an array.")


def _enum(value, allowed, path):
    if not isinstance(value, str) or value not in allowed:
        raise ContractError(f"{path} has an unsupported value.")


def _source_shape(source, path):
    if source is None:
        return
    _object(source, ("kind", "ref", "field", "quote"), path)
    _enum(
        source["kind"],
        {"CUSTOMER_MESSAGE", "ORDER", "ORDER_ITEM", "RETURN_HISTORY"},
        f"{path}.kind",
    )
    _string(source["ref"], f"{path}.ref")
    _string(source["field"], f"{path}.field")
    _nullable_string(source["quote"], f"{path}.quote")


def _parse_response(response):
    if isinstance(response, str):
        try:
            response = json.loads(
                response,
                parse_constant=lambda value: (_ for _ in ()).throw(
                    ContractError(f"Invalid JSON constant: {value}.")
                ),
            )
        except json.JSONDecodeError as exc:
            raise ContractError(f"Invalid JSON: {exc.msg}.") from exc
    envelope = _object(response, ("model_result",), "response")
    model = _object(
        envelope["model_result"],
        (
            "case_id",
            "items",
            "facts",
            "route",
            "applied_rules",
            "history_analysis",
            "missing_information",
            "questions_for_customer",
            "risks",
            "route_rationale",
            "customer_draft",
            "manager_note",
        ),
        "model_result",
    )

    _string(model["case_id"], "model_result.case_id")
    _enum(model["route"], ROUTES, "model_result.route")
    for key in ("route_rationale", "customer_draft", "manager_note"):
        _string(model[key], f"model_result.{key}", allow_empty=True)
    customer_draft = unicodedata.normalize("NFKC", model["customer_draft"]).casefold()
    if any(phrase in customer_draft for phrase in CLIENT_DRAFT_FORBIDDEN):
        raise ContractError("customer_draft contains a decision or internal manager information.")

    _array(model["items"], "model_result.items")
    for index, item in enumerate(model["items"]):
        path = f"model_result.items[{index}]"
        _object(
            item,
            (
                "line_id",
                "candidate_line_ids",
                "sku",
                "reason_code",
                "reason_detail",
                "reason_source",
                "relevance",
            ),
            path,
        )
        _nullable_string(item["line_id"], f"{path}.line_id")
        _array(item["candidate_line_ids"], f"{path}.candidate_line_ids")
        for candidate in item["candidate_line_ids"]:
            _string(candidate, f"{path}.candidate_line_ids[]")
        if len(set(item["candidate_line_ids"])) != len(item["candidate_line_ids"]):
            raise ContractError(f"{path}.candidate_line_ids contains duplicates.")
        _nullable_string(item["sku"], f"{path}.sku")
        _enum(item["reason_code"], REASON_CODES, f"{path}.reason_code")
        _nullable_string(item["reason_detail"], f"{path}.reason_detail")
        _source_shape(item["reason_source"], f"{path}.reason_source")
        _string(item["relevance"], f"{path}.relevance", allow_empty=True)
        if item["reason_code"] == "UNKNOWN":
            if item["reason_detail"] is not None or item["reason_source"] is not None:
                raise ContractError(f"{path} UNKNOWN reason cannot include a detail or source.")
        elif item["reason_detail"] is None or item["reason_source"] is None:
            raise ContractError(f"{path} established reason requires detail and source.")

    _array(model["facts"], "model_result.facts")
    for index, fact in enumerate(model["facts"]):
        path = f"model_result.facts[{index}]"
        _object(
            fact,
            ("item_line_id", "key", "value", "source"),
            path,
        )
        _nullable_string(fact["item_line_id"], f"{path}.item_line_id")
        _enum(fact["key"], ALL_FACT_KEYS, f"{path}.key")
        if fact["key"] in COMMON_FACTS | STRING_FACTS_BY_CATEGORY["HIGH_VALUE_ELECTRONICS"]:
            _nullable_string(fact["value"], f"{path}.value")
        else:
            _enum(fact["value"], {"YES", "NO", "UNKNOWN"}, f"{path}.value")
        _source_shape(fact["source"], f"{path}.source")
        unknown = fact["value"] in (None, "UNKNOWN")
        if unknown and fact["source"] is not None:
            raise ContractError(f"{path} unknown value must not claim a source.")
        if not unknown and fact["source"] is None:
            raise ContractError(f"{path} confirmed value requires a source.")

    _array(model["applied_rules"], "model_result.applied_rules")
    seen_rules = set()
    for index, applied in enumerate(model["applied_rules"]):
        path = f"model_result.applied_rules[{index}]"
        _object(applied, ("rule_id", "fact_keys", "rationale"), path)
        _enum(applied["rule_id"], RULE_IDS, f"{path}.rule_id")
        if applied["rule_id"] in seen_rules:
            raise ContractError(f"{path}.rule_id is duplicated.")
        seen_rules.add(applied["rule_id"])
        _array(applied["fact_keys"], f"{path}.fact_keys")
        for fact_key in applied["fact_keys"]:
            _enum(fact_key, ALL_FACT_KEYS, f"{path}.fact_keys[]")
        _string(applied["rationale"], f"{path}.rationale", allow_empty=True)

    history = model["history_analysis"]
    _object(history, ("checked", "candidates", "conclusion"), "model_result.history_analysis")
    if type(history["checked"]) is not bool:
        raise ContractError("model_result.history_analysis.checked must be boolean.")
    _enum(
        history["conclusion"],
        {"NONE_FOUND", "POSSIBLE_MATCH", "CONFIRMED_MATCH", "UNCERTAIN"},
        "model_result.history_analysis.conclusion",
    )
    _array(history["candidates"], "model_result.history_analysis.candidates")
    for index, candidate in enumerate(history["candidates"]):
        path = f"model_result.history_analysis.candidates[{index}]"
        _object(
            candidate,
            (
                "record_id",
                "item_line_id",
                "item_match",
                "reason_code",
                "basis_match",
                "evidence_fact_keys",
            ),
            path,
        )
        _string(candidate["record_id"], f"{path}.record_id")
        _nullable_string(candidate["item_line_id"], f"{path}.item_line_id")
        _enum(candidate["item_match"], {"SAME", "DIFFERENT", "UNCERTAIN"}, f"{path}.item_match")
        _enum(candidate["reason_code"], REASON_CODES, f"{path}.reason_code")
        _enum(candidate["basis_match"], {"SAME", "DIFFERENT", "UNCERTAIN"}, f"{path}.basis_match")
        _array(candidate["evidence_fact_keys"], f"{path}.evidence_fact_keys")
        for fact_key in candidate["evidence_fact_keys"]:
            _enum(fact_key, ALL_FACT_KEYS, f"{path}.evidence_fact_keys[]")

    _array(model["missing_information"], "model_result.missing_information")
    for index, missing in enumerate(model["missing_information"]):
        path = f"model_result.missing_information[{index}]"
        _object(missing, ("item_line_id", "field", "why", "rule_ids"), path)
        _nullable_string(missing["item_line_id"], f"{path}.item_line_id")
        _string(missing["field"], f"{path}.field")
        _string(missing["why"], f"{path}.why", allow_empty=True)
        _array(missing["rule_ids"], f"{path}.rule_ids")
        for rule_id in missing["rule_ids"]:
            _enum(rule_id, RULE_IDS, f"{path}.rule_ids[]")

    _array(model["questions_for_customer"], "model_result.questions_for_customer")
    for question in model["questions_for_customer"]:
        _string(question, "model_result.questions_for_customer[]")

    _array(model["risks"], "model_result.risks")
    for index, risk in enumerate(model["risks"]):
        path = f"model_result.risks[{index}]"
        _object(risk, ("type", "description", "item_line_id", "fact_keys"), path)
        _enum(risk["type"], RISK_TYPES, f"{path}.type")
        _string(risk["description"], f"{path}.description")
        _nullable_string(risk["item_line_id"], f"{path}.item_line_id")
        _array(risk["fact_keys"], f"{path}.fact_keys")
        for fact_key in risk["fact_keys"]:
            _enum(fact_key, ALL_FACT_KEYS, f"{path}.fact_keys[]")
    return model


def _validate_customer_source(connection, source, case_id):
    if source is None:
        return
    if source["kind"] != "CUSTOMER_MESSAGE":
        raise ContractError(
            "Model fact sources must refer to a customer message; structured order "
            "attributes are supplied and checked by the server."
        )
    if source["field"] != "body" or source["quote"] is None:
        raise ContractError("Customer message sources require field='body' and a quote.")
    if not source["quote"].strip():
        raise ContractError("Customer message source quote must not be empty.")
    row = connection.execute(
        """
        SELECT body
        FROM case_messages
        WHERE id = ? AND case_id = ? AND author_role = 'CUSTOMER'
        """,
        (source["ref"], case_id),
    ).fetchone()
    if row is None or source["quote"] not in row["body"]:
        raise ContractError("Customer message source or exact quote could not be verified.")


def _obvious_quote_conflict(fact_key, value, quote):
    phrases = OBVIOUS_OPPOSITE_PHRASES.get((fact_key, value), ())
    normalized_quote = unicodedata.normalize("NFKC", quote).casefold()
    for phrase in phrases:
        start = normalized_quote.find(phrase)
        if start < 0:
            continue
        prefix = normalized_quote[max(0, start - 12) : start]
        if re.search(r"\bне\s*[,:;—-]?\s*$", prefix):
            continue
        return True
    return False


def _reason_source_supports_code(item):
    terms = REASON_CODE_TERMS.get(item["reason_code"])
    if not terms:
        return False
    content = unicodedata.normalize("NFKC", item["reason_detail"]).casefold()
    quote = unicodedata.normalize("NFKC", item["reason_source"]["quote"]).casefold()
    return any(term in content or term in quote for term in terms)


def _source_item_name_prefixes(name):
    generic_terms = {"комплект", "набор", "товар", "см", "мм"}
    return {
        token[:4]
        for token in re.findall(r"[^\W_]+", name.casefold(), flags=re.UNICODE)
        if len(token) >= 4 and token not in generic_terms
    }


def _source_mentions_distinct_item(item_name, other_names, quote):
    own_prefixes = _source_item_name_prefixes(item_name)
    other_prefixes = set().union(
        *(_source_item_name_prefixes(name) for name in other_names)
    ) if other_names else set()
    distinct_prefixes = own_prefixes - other_prefixes
    quote_prefixes = {
        token[:4]
        for token in re.findall(r"[^\W_]+", quote.casefold(), flags=re.UNICODE)
        if len(token) >= 4
    }
    return bool(distinct_prefixes.intersection(quote_prefixes))


def _home_goods_reason_is_source_supported(item, items, case_items):
    source = item.get("reason_source")
    if not isinstance(source, dict):
        return False
    quote = unicodedata.normalize("NFKC", source.get("quote", "")).casefold()
    detail = unicodedata.normalize("NFKC", item.get("reason_detail", "")).casefold()
    normalized_quote = " ".join(
        "".join(
            character
            for character in quote
            if not unicodedata.category(character).startswith("P")
        ).split()
    )
    normalized_detail = " ".join(
        "".join(
            character
            for character in detail
            if not unicodedata.category(character).startswith("P")
        ).split()
    )
    current_item = next(
        (row for row in case_items if row["line_id"] == item["line_id"]),
        None,
    )
    if current_item is None or current_item["category"] != "HOME_GOODS":
        return False
    other_names = [
        row["name"]
        for row in case_items
        if row["line_id"] != item["line_id"]
    ]
    if item["reason_code"] == "OTHER" and normalized_detail and normalized_detail in normalized_quote:
        detail_is_item_specific = not other_names or _source_mentions_distinct_item(
            current_item["name"],
            other_names,
            normalized_detail,
        )
        if detail_is_item_specific:
            return True

    return_items = ("вернуть", "возврат", "сдать", "возвращ")
    joint_items = ("вместе", "комплектом", "набором", "совместно", "одновременно")
    joint_claims = [
        sentence
        for sentence in re.split(r"[.!?;\n]+", quote)
        if any(term in sentence for term in return_items)
        and any(term in sentence for term in joint_items)
    ]
    if not joint_claims:
        return False

    if not any(
        _source_mentions_distinct_item(current_item["name"], other_names, claim)
        for claim in joint_claims
    ):
        return False

    for other in items:
        if (
            other["line_id"] == item["line_id"]
            or other["reason_code"] != "NOT_SUITABLE"
            or not _reason_source_supports_code(other)
        ):
            continue
        other_source = other.get("reason_source")
        if (
            not isinstance(other_source, dict)
            or other_source.get("ref") != source.get("ref")
            or other_source.get("quote") != source.get("quote")
        ):
            continue
        other_item = next(
            (row for row in case_items if row["line_id"] == other["line_id"]),
            None,
        )
        if (
            other_item is not None
            and other_item["category"] == "HOME_GOODS"
            and any(
                _source_mentions_distinct_item(
                    other_item["name"],
                    [
                        row["name"]
                        for row in case_items
                        if row["line_id"] != other["line_id"]
                    ],
                    claim,
                )
                for claim in joint_claims
            )
        ):
            return True
    return False


def _risk_facts_are_source_supported(risk, facts_by_scope):
    line_id = risk["item_line_id"]
    fact_keys = set(risk["fact_keys"])
    if line_id is None or not fact_keys:
        return False
    for key in fact_keys:
        values = facts_by_scope.get((line_id, key), [])
        if (
            not values
            or any(value in (None, "", "UNKNOWN") for value in values)
            or len(set(values)) != 1
        ):
            return False
    return True


def _damage_risk_applicability(
    risk, items, case_items, facts_by_scope, conflicting_facts, customer_messages
):
    line_id = risk["item_line_id"]
    item = next((row for row in items if row["line_id"] == line_id), None)
    db_item = next((row for row in case_items if row["line_id"] == line_id), None)
    use_keys = {"connected_to_personal_device", "used_as_intended"}
    supported_keys = use_keys | {"package_opened", "condition_description"}
    # A textual context fact is not a boolean. Keep possible damage or
    # uncertainty blocking, including indications outside the selected quote.
    damage_pattern = re.compile(
        r"поврежд|царап|\bскол|трещ|вмят|слом|полом|разбит|разбил|дефект|"
        r"пот[её]рт|надрыв|порван|удар|упал|урони|не уверен|не знаю|возможно|"
        r"подозрен|damage|broken|scratch|crack|dent|defect",
        re.IGNORECASE,
    )
    context_texts = [risk["description"], *customer_messages]
    context_texts.extend(facts_by_scope.get((line_id, "condition_description"), []))
    context_texts.extend(facts_by_scope.get((None, "condition_description"), []))
    # Explicitly confirmed NO is handled by existing structured checks; this
    # conservative text guard may still retain manual review on ambiguous prose.
    possible_damage = any(damage_pattern.search(str(text)) for text in context_texts)
    if (
        conflicting_facts
        or possible_damage
        or item is None
        or db_item is None
        or db_item["category"] != "PERSONAL_ELECTRONICS"
        or item["reason_code"] != "NOT_SUITABLE"
        or not _reason_source_supports_code(item)
        or not risk["fact_keys"]
        or not set(risk["fact_keys"]).issubset(supported_keys)
        or not set(risk["fact_keys"]).intersection(use_keys)
        or not _risk_facts_are_source_supported(risk, facts_by_scope)
        or any(
            set(facts_by_scope.get((line_id, key), [])) != {"YES"}
            for key in risk["fact_keys"]
            if key != "condition_description"
        )
        or "YES" in facts_by_scope.get((line_id, "item_damaged"), [])
    ):
        return None, "повреждение или независимость основания отказа не подтверждены"
    return (
        False,
        "заявка основана только на подтверждённых фактах подключения/использования; "
        "отдельное заявление о повреждении не подтверждено",
    )


def _conflicting_facts_risk_applicability(
    risk,
    items,
    case_items,
    facts_by_scope,
    conflicting_facts,
):
    line_id = risk["item_line_id"]
    item = next((row for row in items if row["line_id"] == line_id), None)
    db_item = next((row for row in case_items if row["line_id"] == line_id), None)
    compatible_use_facts = {"connected_to_personal_device", "used_as_intended"}
    if (
        conflicting_facts
        or item is None
        or db_item is None
        or db_item["category"] != "PERSONAL_ELECTRONICS"
        or item["reason_code"] != "NOT_SUITABLE"
        or not _reason_source_supports_code(item)
        or not risk["fact_keys"]
        or not set(risk["fact_keys"]).issubset(compatible_use_facts)
        or not _risk_facts_are_source_supported(risk, facts_by_scope)
        or any(
            set(facts_by_scope.get((line_id, key), [])) != {"YES"}
            for key in risk["fact_keys"]
        )
    ):
        return None, "противоречие подтверждено либо его нельзя разрешить"
    return (
        False,
        "для персональной электроники подтверждены совместимые причина NOT_SUITABLE "
        "и факты подключения/использования без противоречий",
    )


def _high_value_risk_applicability(risk, case_items, facts_by_scope):
    line_id = risk["item_line_id"]
    if line_id is None:
        return None, "позиция риска не установлена"
    item = next((row for row in case_items if row["line_id"] == line_id), None)
    if item is None:
        return None, "позиция риска не найдена в заказе"
    if item["category"] != "HIGH_VALUE_ELECTRONICS":
        return False, f"категория позиции — {item['category']}"
    if item["price_rub"] >= 30000:
        return True, "цена позиции не ниже 30 000 ₽"
    damage_values = facts_by_scope.get((line_id, "item_damaged"), [])
    if "YES" in damage_values:
        return True, "для позиции подтверждено повреждение"
    if "NO" in damage_values:
        return False, "цена ниже 30 000 ₽ и повреждение не заявлено"
    return None, "недостаточно данных о повреждении позиции"


def _date_value(value):
    if not value:
        return None
    try:
        if "T" in value or " " in value:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def normalize_reason_key(reason_code, reason_detail):
    normalized = unicodedata.normalize("NFKC", reason_detail).casefold()
    normalized = "".join(
        character
        for character in normalized
        if not unicodedata.category(character).startswith("P")
    )
    normalized = " ".join(normalized.split())
    return f"{reason_code}:{normalized}"


def _word_stem(value):
    word = unicodedata.normalize("NFKC", value).casefold()
    for suffix in (
        "иями", "ями", "ами", "ого", "ему", "ыми", "ими", "ее", "ие",
        "ые", "ое", "ей", "ий", "ый", "ой", "ая", "яя", "ое", "ее",
        "ам", "ям", "ах", "ях", "ом", "ем", "а", "я", "ы", "и", "е",
        "у", "ю", "ь",
    ):
        if len(word) - len(suffix) >= 5 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def _history_item_match_without_line_id(connection, order_number, summary, current):
    order_items = connection.execute(
        """
        SELECT line_id, name
        FROM order_items
        WHERE order_number = ?
        ORDER BY line_id
        """,
        (order_number,),
    ).fetchall()
    if len(order_items) == 1:
        return order_items[0]["line_id"] == current["line_id"], False

    summary_words = {
        _word_stem(token)
        for token in re.findall(r"[^\W_]+", summary.casefold(), flags=re.UNICODE)
        if len(token) >= 5
    }
    candidates = []
    for order_item in order_items:
        item_words = {
            _word_stem(token)
            for token in re.findall(r"[^\W_]+", order_item["name"].casefold(), flags=re.UNICODE)
            if len(token) >= 5
        }
        if item_words.intersection(summary_words):
            candidates.append(order_item["line_id"])
    if len(candidates) != 1:
        return False, True
    return candidates[0] == current["line_id"], False


def _add_check(checks, name, result, message):
    checks.append({"check": name, "result": result, "message": message})


def build_customer_questions(missing_information):
    return [
        QUESTION_TEXT.get(
            entry["field"],
            "Уточните, пожалуйста, недостающие сведения по обращению.",
        )
        for entry in missing_information
    ]


def _server_result(
    status,
    analyzed_version,
    current_version,
    effective_route,
    checks,
    blocking_reasons,
    checked_at,
):
    if status not in STATUSES:
        raise ValueError(f"Unsupported server validation status: {status}")
    if not any(check["check"] == "ROUTE_COMPARISON" for check in checks):
        _add_check(
            checks,
            "ROUTE_COMPARISON",
            "NOT_RUN",
            "Сравнение маршрутов не выполнено: предыдущая обязательная проверка не пройдена.",
        )
    return {
        "validation_id": f"VAL-{uuid.uuid4()}",
        "status": status,
        "analyzed_context_version": analyzed_version,
        "current_context_version": current_version,
        "policy_version": _policy_version(),
        "effective_route": effective_route,
        "checked_at": checked_at,
        "checks": checks,
        "blocking_reasons": blocking_reasons,
    }


def _validate_history_candidates(connection, model, order_number, line_ids):
    uncertain = []
    for candidate in model["history_analysis"]["candidates"]:
        record = connection.execute(
            "SELECT order_number, item_line_id FROM return_history WHERE record_id = ?",
            (candidate["record_id"],),
        ).fetchone()
        if record is None or record["order_number"] != order_number:
            raise ContractError("History candidate does not belong to this order.")
        if candidate["item_line_id"] is not None:
            if candidate["item_line_id"] not in line_ids:
                raise ContractError("History candidate references an unknown order item.")
            if (
                record["item_line_id"] is not None
                and candidate["item_line_id"] != record["item_line_id"]
            ):
                raise ContractError("History candidate item conflicts with the stored record.")
    return uncertain


def _find_processed_matches(connection, order_number, case_id, items):
    matches = set()
    uncertain = []
    if order_number is None:
        return matches, uncertain

    for item in items:
        line_id = item["line_id"]
        if line_id is None or item["reason_code"] == "UNKNOWN":
            continue
        key = normalize_reason_key(item["reason_code"], item["reason_detail"])
        authorization = connection.execute(
            """
            SELECT 1
            FROM return_authorization_items AS rai
            JOIN return_authorizations AS ra
              ON ra.authorization_id = rai.authorization_id
            WHERE rai.order_number = ?
              AND rai.line_id = ?
              AND rai.reason_code = ?
              AND rai.reason_key = ?
            LIMIT 1
            """,
            (order_number, line_id, item["reason_code"], key),
        ).fetchone()
        if authorization is not None:
            matches.add(line_id)

    history_rows = connection.execute(
        """
        SELECT record_id, item_line_id, reason_code, reason_detail, status
        FROM return_history
        WHERE order_number = ?
        """,
        (order_number,),
    ).fetchall()
    order_line_ids = {
        row["line_id"]
        for row in connection.execute(
            "SELECT line_id FROM order_items WHERE order_number = ?",
            (order_number,),
        ).fetchall()
    }
    selected_items = {item["line_id"]: item for item in items if item["line_id"] is not None}
    for row in history_rows:
        if row["status"] == "INFORMATION_PROVIDED":
            continue
        if row["status"] not in PROCESSED_HISTORY_STATUSES:
            uncertain.append(
                f"История {row['record_id']} имеет неподдерживаемый статус; требуется ручная проверка."
            )
            continue
        if row["item_line_id"] is not None and row["item_line_id"] not in order_line_ids:
            uncertain.append(
                f"История {row['record_id']} ссылается на позицию, которой нет в заказе."
            )
            continue
        if row["item_line_id"] is None:
            historical_reason = HISTORICAL_REASON_CODE_MAP.get(
                row["reason_code"], row["reason_code"]
            )
            if historical_reason not in REASON_CODES:
                if selected_items:
                    uncertain.append(
                        f"Основание в истории {row['record_id']} нельзя нормализовать."
                    )
                continue
            for current in selected_items.values():
                item_matches, item_uncertain = _history_item_match_without_line_id(
                    connection,
                    order_number,
                    row["reason_detail"],
                    current,
                )
                if item_uncertain:
                    uncertain.append(
                        f"Товар в обработанной истории {row['record_id']} "
                        "нельзя однозначно сопоставить с позицией заказа."
                    )
                    break
                if not item_matches:
                    continue
                if historical_reason == current["reason_code"]:
                    matches.add(current["line_id"])
            continue
        current = selected_items.get(row["item_line_id"])
        if current is None:
            continue
        if row["reason_code"] not in REASON_CODES:
            uncertain.append(
                f"Основание в истории {row['record_id']} не нормализовано проверенным способом."
            )
            continue
        previous_key = normalize_reason_key(row["reason_code"], row["reason_detail"])
        current_key = normalize_reason_key(current["reason_code"], current["reason_detail"])
        if row["reason_code"] == current["reason_code"] and previous_key == current_key:
            matches.add(row["item_line_id"])

    previous_cases = connection.execute(
        """
        SELECT c.case_id, c.status, md.selected_route, ar.model_result_json,
               ar.server_validation_json
        FROM cases AS c
        LEFT JOIN manager_decisions AS md ON md.case_id = c.case_id
        LEFT JOIN analysis_runs AS ar ON ar.run_id = md.analysis_run_id
        WHERE c.order_number = ?
          AND c.case_id <> ?
          AND c.status IN ('RETURN_AUTHORIZED', 'RETURN_DENIED', 'CLOSED_DUPLICATE')
        """,
        (order_number, case_id),
    ).fetchall()
    for previous in previous_cases:
        if previous["model_result_json"] is None or previous["server_validation_json"] is None:
            uncertain.append(
                f"Обработанное дело {previous['case_id']} нельзя надёжно сопоставить с позицией и основанием."
            )
            continue
        try:
            old_result = json.loads(previous["model_result_json"])
            validation = json.loads(previous["server_validation_json"])
        except json.JSONDecodeError:
            uncertain.append(
                f"Данные обработанного дела {previous['case_id']} повреждены."
            )
            continue
        if not isinstance(old_result, dict) or not isinstance(validation, dict):
            uncertain.append(
                f"Данные обработанного дела {previous['case_id']} имеют некорректную структуру."
            )
            continue
        old_model = old_result.get("model_result", old_result)
        if (
            not isinstance(old_model, dict)
            or validation.get("status") != "PASS"
            or not isinstance(old_model.get("items"), list)
        ):
            uncertain.append(
                f"Проверка обработанного дела {previous['case_id']} не подтверждена сервером."
            )
            continue
        for old_item in old_model["items"]:
            if not isinstance(old_item, dict):
                uncertain.append(
                    f"Позицию обработанного дела {previous['case_id']} нельзя проверить."
                )
                continue
            line_id = old_item.get("line_id")
            current = selected_items.get(line_id)
            old_code = old_item.get("reason_code")
            old_detail = old_item.get("reason_detail")
            if current is None:
                continue
            if old_code not in REASON_CODES or not isinstance(old_detail, str):
                uncertain.append(
                    f"Основание обработанного дела {previous['case_id']} нельзя нормализовать."
                )
                continue
            if (
                old_code == current["reason_code"]
                and normalize_reason_key(old_code, old_detail)
                == normalize_reason_key(current["reason_code"], current["reason_detail"])
            ):
                matches.add(line_id)
    return matches, uncertain


def _has_processed_history(connection, order_number, case_id):
    if order_number is None:
        return False
    history = connection.execute(
        """
        SELECT 1
        FROM return_history
        WHERE order_number = ? AND COALESCE(status, '') <> 'INFORMATION_PROVIDED'
        LIMIT 1
        """,
        (order_number,),
    ).fetchone()
    if history is not None:
        return True
    previous_case = connection.execute(
        """
        SELECT 1
        FROM cases
        WHERE order_number = ?
          AND case_id <> ?
          AND status IN ('RETURN_AUTHORIZED', 'RETURN_DENIED', 'CLOSED_DUPLICATE')
        LIMIT 1
        """,
        (order_number, case_id),
    ).fetchone()
    return previous_case is not None


def assess_required_facts(order, case_items, items, facts_by_scope, current_facts):
    missing_facts = []
    if order is None:
        missing_facts.append((None, "order_number"))
    if not items:
        missing_facts.append((None, "item_line_id"))
    for item in items:
        if item["line_id"] is None and not item["candidate_line_ids"]:
            missing_facts.append((None, "item_line_id"))
        elif item["line_id"] is None and len(item["candidate_line_ids"]) == 1:
            missing_facts.append((None, "item_line_id"))
        elif item["reason_code"] == "UNKNOWN":
            missing_facts.append((item["line_id"], "reason_code"))
    assessed_items = []
    for item in items:
        line_id = item["line_id"]
        if line_id is None:
            continue
        db_item = next(row for row in case_items if row["line_id"] == line_id)
        category = db_item["category"]
        required = set(REQUIRED_FACTS_BY_CATEGORY.get(category, ()))
        if category == "KITCHEN_APPLIANCES" and item["reason_code"] == "MALFUNCTION":
            required.add("turned_on_after_delivery")
        for key in required:
            values = facts_by_scope.get((line_id, key), [])
            current = next(
                (
                    row["value"]
                    for row in current_facts
                    if row["item_line_id"] == line_id and row["fact_key"] == key
                ),
                None,
            )
            if current is not None:
                values = [current]
            if not values or all(value in (None, "UNKNOWN", "") for value in values):
                missing_facts.append((line_id, key))
        assessed_items.append(
            {
                "item": item,
                "db_item": db_item,
                "category": category,
                "facts": {
                    key: (
                        next(
                            (
                                row["value"]
                                for row in current_facts
                                if row["item_line_id"] == line_id and row["fact_key"] == key
                            ),
                            None,
                        )
                        or (values[0] if values else None)
                    )
                    for (scope, key), values in facts_by_scope.items()
                    if scope == line_id
                },
            }
        )

    known_denial_lines = set()
    for assessed in assessed_items:
        item = assessed["item"]
        values = assessed["facts"]
        category = assessed["category"]
        if category == "APPAREL" and (
            values.get("worn_outside_tryon") == "YES"
            or values.get("tags_on_item") == "NO"
            or values.get("set_complete") == "NO"
        ):
            known_denial_lines.add(item["line_id"])
        elif (
            category == "PERSONAL_ELECTRONICS"
            and item["reason_code"] == "NOT_SUITABLE"
            and (
                values.get("connected_to_personal_device") == "YES"
                or values.get("used_as_intended") == "YES"
            )
        ):
            known_denial_lines.add(item["line_id"])
        elif category == "HOME_GOODS" and (
            values.get("item_damaged") == "YES"
            or values.get("installation_traces") == "YES"
            or values.get("set_complete") == "NO"
        ):
            known_denial_lines.add(item["line_id"])
        elif (
            category == "WEARABLE_ELECTRONICS"
            and item["reason_code"] == "NOT_SUITABLE"
            and any(
                values.get(key) == "YES"
                for key in ("connected_to_phone", "account_created", "user_data_added")
            )
        ):
            known_denial_lines.add(item["line_id"])
    if assessed_items and all(
        assessed["item"]["line_id"] in known_denial_lines for assessed in assessed_items
    ):
        missing_facts = [
            (line_id, key)
            for line_id, key in missing_facts
            if line_id not in known_denial_lines
        ]
    return missing_facts, assessed_items


def build_missing_information(connection, case_id, items, facts):
    case = connection.execute(
        "SELECT order_number FROM cases WHERE case_id = ?",
        (case_id,),
    ).fetchone()
    if case is None:
        raise ContractError("Case does not exist.")
    order_number = case["order_number"]
    order = (
        connection.execute(
            "SELECT order_number FROM orders WHERE order_number = ?",
            (order_number,),
        ).fetchone()
        if order_number is not None
        else None
    )
    case_items = (
        connection.execute(
            "SELECT line_id, category FROM order_items WHERE order_number = ?",
            (order_number,),
        ).fetchall()
        if order is not None
        else []
    )
    current_facts = connection.execute(
        """
        SELECT item_line_id, fact_key, value
        FROM case_facts
        WHERE case_id = ? AND is_current = 1
        """,
        (case_id,),
    ).fetchall()
    facts_by_scope = {}
    for fact in facts:
        facts_by_scope.setdefault((fact["item_line_id"], fact["key"]), []).append(fact["value"])
    for fact in current_facts:
        facts_by_scope.setdefault((fact["item_line_id"], fact["fact_key"]), []).append(
            fact["value"]
        )

    missing_facts, _assessed_items = assess_required_facts(
        order,
        case_items,
        items,
        facts_by_scope,
        current_facts,
    )
    categories = {row["line_id"]: row["category"] for row in case_items}
    missing_information = []
    seen = set()
    for line_id, field in missing_facts:
        key = (line_id, field)
        if key in seen:
            continue
        seen.add(key)
        rule_ids = ["P-2"]
        if line_id is not None and line_id in categories:
            rule_ids.append(CATEGORY_RULE[categories[line_id]])
        missing_information.append(
            {
                "item_line_id": line_id,
                "field": field,
                "why": "Обязательное значение не подтверждено сохранёнными фактами или сообщениями клиента.",
                "rule_ids": rule_ids,
            }
        )
    return missing_information


def build_history_summary(connection, case_id, items):
    case = connection.execute(
        "SELECT order_number FROM cases WHERE case_id = ?",
        (case_id,),
    ).fetchone()
    if case is None:
        raise ContractError("Case does not exist.")
    order_number = case["order_number"]
    duplicate_lines, uncertain = _find_processed_matches(
        connection,
        order_number,
        case_id,
        items,
    )
    selected_lines = [item["line_id"] for item in items]
    duplicate = bool(items) and all(
        line_id is not None and line_id in duplicate_lines
        for line_id in selected_lines
    )
    if duplicate:
        conclusion = "CONFIRMED_MATCH"
    elif duplicate_lines:
        conclusion = "POSSIBLE_MATCH"
    elif uncertain:
        conclusion = "UNCERTAIN"
    else:
        conclusion = "NONE_FOUND"

    candidates = []
    if order_number is not None and duplicate_lines:
        rows = connection.execute(
            """
            SELECT record_id, item_line_id, reason_code, reason_detail
            FROM return_history
            WHERE order_number = ? AND item_line_id IS NOT NULL
            """,
            (order_number,),
        ).fetchall()
        selected_items = {
            item["line_id"]: item for item in items if item["line_id"] is not None
        }
        for row in rows:
            current = selected_items.get(row["item_line_id"])
            historical_reason = HISTORICAL_REASON_CODE_MAP.get(
                row["reason_code"], row["reason_code"]
            )
            if (
                current is None
                or row["item_line_id"] not in duplicate_lines
                or historical_reason not in REASON_CODES
            ):
                continue
            basis_match = (
                "SAME"
                if historical_reason == current["reason_code"]
                and normalize_reason_key(historical_reason, row["reason_detail"])
                == normalize_reason_key(
                    current["reason_code"],
                    current["reason_detail"],
                )
                else "DIFFERENT"
            )
            candidates.append(
                {
                    "record_id": row["record_id"],
                    "item_line_id": row["item_line_id"],
                    "item_match": "SAME",
                    "reason_code": historical_reason,
                    "basis_match": basis_match,
                    "evidence_fact_keys": [],
                }
            )
    return {
        "checked": True,
        "candidates": candidates,
        "conclusion": conclusion,
    }


def validate_recommendation(
    connection,
    response,
    *,
    expected_case_id,
    analyzed_context_version,
    checked_at=None,
):
    """Validate a model response without changing database state.

    The returned server_validation object is separate from the model's response.
    """
    if not isinstance(connection, sqlite3.Connection):
        raise TypeError("connection must be a sqlite3.Connection.")
    _string(expected_case_id, "expected_case_id")
    if type(analyzed_context_version) is not int or analyzed_context_version < 1:
        raise ValueError("analyzed_context_version must be a positive integer.")
    if checked_at is None:
        checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    else:
        _string(checked_at, "checked_at")
        try:
            datetime.fromisoformat(checked_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("checked_at must be an ISO-8601 datetime.") from exc

    checks = []
    blocking = []
    try:
        model = _parse_response(response)
        if model["case_id"] != expected_case_id:
            raise ContractError("model_result.case_id does not match the requested case.")
    except ContractError as exc:
        _add_check(checks, "STRUCTURE_AND_SOURCES", "FAIL", str(exc))
        return _server_result(
            "REJECTED",
            analyzed_context_version,
            None,
            None,
            checks,
            [str(exc)],
            checked_at,
        )

    case = connection.execute(
        """
        SELECT case_id, status, opened_at, order_number, context_version
        FROM cases
        WHERE case_id = ?
        """,
        (expected_case_id,),
    ).fetchone()
    if case is None:
        message = "Case does not exist."
        _add_check(checks, "CASE_ORDER_ITEMS", "FAIL", message)
        return _server_result(
            "REJECTED",
            analyzed_context_version,
            None,
            None,
            checks,
            [message],
            checked_at,
        )
    current_version = case["context_version"]
    _add_check(checks, "STRUCTURE_AND_SOURCES", "PASS", "JSON-контракт проверен.")
    if analyzed_context_version != current_version:
        message = "Результат относится к устаревшей версии контекста."
        _add_check(checks, "CONTEXT_VERSION", "STALE", message)
        return _server_result(
            "STALE_CONTEXT",
            analyzed_context_version,
            current_version,
            None,
            checks,
            [message],
            checked_at,
        )
    if case["status"] in TERMINAL_CASE_STATUSES:
        message = f"Дело находится в конечном состоянии {case['status']}."
        _add_check(checks, "CASE_STATUS", "FAIL", message)
        return _server_result(
            "REJECTED",
            analyzed_context_version,
            current_version,
            None,
            checks,
            [message],
            checked_at,
        )
    _add_check(checks, "CONTEXT_VERSION", "PASS", "Версия контекста актуальна.")

    order_number = case["order_number"]
    order = None
    if order_number is not None:
        order = connection.execute(
            "SELECT * FROM orders WHERE order_number = ?",
            (order_number,),
        ).fetchone()
    if order_number is None or order is None:
        blocking.append("Не найден заказ; требуется уточнение номера заказа.")
        _add_check(checks, "CASE_ORDER_ITEMS", "INCOMPLETE", blocking[-1])
        case_items = []
    else:
        case_items = connection.execute(
            "SELECT * FROM order_items WHERE order_number = ?",
            (order_number,),
        ).fetchall()
        _add_check(checks, "CASE_ORDER_ITEMS", "PASS", "Заказ и его позиции загружены из SQLite.")

    items = model["items"]
    line_ids = {row["line_id"] for row in case_items}
    selected_lines = set()
    item_errors = []
    uncertain_item_match = False
    for item in items:
        if item["line_id"] is None:
            for candidate in item["candidate_line_ids"]:
                if candidate not in line_ids:
                    item_errors.append(f"Неизвестная позиция-кандидат {candidate}.")
            if item["candidate_line_ids"]:
                blocking.append("Товар нельзя однозначно связать с позицией заказа.")
                if len(item["candidate_line_ids"]) > 1:
                    uncertain_item_match = True
            else:
                blocking.append("Позиция товара не установлена; запросить уточнение.")
            continue
        if item["line_id"] not in line_ids:
            item_errors.append(f"Позиция {item['line_id']} не принадлежит заказу.")
            continue
        if item["line_id"] in selected_lines:
            item_errors.append(f"Позиция {item['line_id']} указана более одного раза.")
            continue
        selected_lines.add(item["line_id"])
        db_item = next(row for row in case_items if row["line_id"] == item["line_id"])
        if item["sku"] != db_item["sku"]:
            item_errors.append(f"SKU для позиции {item['line_id']} не совпадает с SQLite.")
        if item["candidate_line_ids"]:
            item_errors.append("Кандидаты не допускаются, если позиция уже выбрана.")
        if item["reason_code"] == "UNKNOWN":
            blocking.append(f"Не установлено основание для позиции {item['line_id']}.")
    if not items:
        blocking.append("Не указана товарная позиция; запросить уточнение.")
    if item_errors:
        blocking.extend(item_errors)
        _add_check(checks, "CASE_ORDER_ITEMS", "FAIL", " ".join(item_errors))
        return _server_result(
            "REJECTED",
            analyzed_context_version,
            current_version,
            None,
            checks,
            blocking,
            checked_at,
        )
    if any(item["line_id"] is None for item in items) or not items:
        _add_check(checks, "CASE_ORDER_ITEMS", "INCOMPLETE", blocking[-1])

    try:
        for item in items:
            if item["reason_source"] is not None:
                _validate_customer_source(connection, item["reason_source"], expected_case_id)
        for fact in model["facts"]:
            _validate_customer_source(connection, fact["source"], expected_case_id)
        for risk in model["risks"]:
            if risk["item_line_id"] is not None and risk["item_line_id"] not in line_ids:
                raise ContractError("Risk references an unknown order item.")
        for missing in model["missing_information"]:
            if missing["item_line_id"] is not None and missing["item_line_id"] not in line_ids:
                raise ContractError("Missing-information entry references an unknown order item.")
        _validate_history_candidates(connection, model, order_number, line_ids)
    except ContractError as exc:
        _add_check(checks, "FACT_SOURCES", "FAIL", str(exc))
        blocking.append(str(exc))
        return _server_result(
            "REJECTED",
            analyzed_context_version,
            current_version,
            None,
            checks,
            blocking,
            checked_at,
        )
    _add_check(checks, "FACT_SOURCES", "PASS", "Цитаты и ссылки на сообщения проверены.")

    item_by_line = {item["line_id"]: item for item in items if item["line_id"] is not None}
    current_facts = connection.execute(
        """
        SELECT item_line_id, fact_key, value
        FROM case_facts
        WHERE case_id = ? AND is_current = 1
        """,
        (expected_case_id,),
    ).fetchall()
    facts_by_scope = {}
    conflicting_facts = []
    fact_errors = []
    for fact in model["facts"]:
        if (
            fact["value"] in ("YES", "NO")
            and fact["source"] is not None
            and _obvious_quote_conflict(
                fact["key"], fact["value"], fact["source"]["quote"]
            )
        ):
            conflicting_facts.append(
                f"Цитата противоречит интерпретации факта {fact['key']}."
            )
        scope_line = fact["item_line_id"]
        if fact["key"] not in COMMON_FACTS:
            if scope_line is not None and scope_line not in item_by_line:
                fact_errors.append(f"Факт {fact['key']} связан с неуказанной позицией.")
                continue
            if scope_line is not None:
                category = next(row["category"] for row in case_items if row["line_id"] == scope_line)
                if category not in FACT_CATEGORIES[fact["key"]]:
                    fact_errors.append(f"Факт {fact['key']} неприменим к категории {category}.")
                    continue
        elif scope_line is not None and scope_line not in item_by_line:
            fact_errors.append(f"Описание состояния связано с неуказанной позицией {scope_line}.")
        facts_by_scope.setdefault((scope_line, fact["key"]), []).append(fact["value"])
    for fact in current_facts:
        key = (fact["item_line_id"], fact["fact_key"])
        existing = facts_by_scope.get(key)
        if existing is None:
            facts_by_scope[key] = [fact["value"]]
        elif any(value != fact["value"] for value in existing):
            conflicting_facts.append(
                f"Факт {fact['fact_key']} расходится с сохранённым менеджером значением."
            )
    if fact_errors:
        _add_check(checks, "FACT_SOURCES", "FAIL", " ".join(fact_errors))
        blocking.extend(fact_errors)
        return _server_result(
            "REJECTED",
            analyzed_context_version,
            current_version,
            None,
            checks,
            blocking,
            checked_at,
        )
    for (scope_line, key), values in facts_by_scope.items():
        if len(set(values)) > 1:
            conflicting_facts.append(
                f"Противоречивые значения факта {key} для позиции {scope_line or 'дела'}."
            )
    blocking.extend(conflicting_facts)
    _add_check(
        checks,
        "CONTRADICTIONS",
        "MANUAL_REVIEW" if conflicting_facts else "PASS",
        " ".join(conflicting_facts) if conflicting_facts else "Явных структурированных противоречий нет.",
    )

    manual_reasons = list(conflicting_facts)
    deferred_manual_reasons = []
    reason_classification_mismatches = []
    reason_classification_warnings = []
    reason_classification_blockers = []
    risk_applicability_warnings = []
    risk_applicability_unresolved = []
    if model["route"] == "MANUAL_REVIEW":
        manual_reasons.append("Модель предложила консервативное ручное рассмотрение.")
    if uncertain_item_match:
        manual_reasons.append("Несколько позиций являются возможными кандидатами обращения.")
    for risk in model["risks"]:
        applicability = None
        explanation = "тип риска требует ручной оценки"
        if risk["type"] == "HIGH_VALUE":
            applicability, explanation = _high_value_risk_applicability(
                risk,
                case_items,
                facts_by_scope,
            )
        elif risk["type"] == "DAMAGE":
            applicability, explanation = _damage_risk_applicability(
                risk,
                items,
                case_items,
                facts_by_scope,
                conflicting_facts,
                [row["body"] for row in connection.execute(
                    "SELECT body FROM case_messages WHERE case_id = ? AND author_role = 'CUSTOMER'",
                    (expected_case_id,),
                )],
            )
        elif risk["type"] == "CONFLICTING_FACTS":
            applicability, explanation = _conflicting_facts_risk_applicability(
                risk,
                items,
                case_items,
                facts_by_scope,
                conflicting_facts,
            )
        if applicability is False:
            risk_applicability_warnings.append(
                f"Сервер признал риск {risk['type']} неприменимым: {explanation}."
            )
        else:
            risk_applicability_unresolved.append(risk["type"])
            if applicability is True:
                manual_reasons.append(
                    f"Подтверждён риск {risk['type']}: {risk['description']}"
                )
            else:
                manual_reasons.append(
                    f"Модель указала риск {risk['type']}: {risk['description']}. "
                    f"Применимость не установлена: {explanation}."
                )
    if order is not None:
        for item in items:
            line_id = item["line_id"]
            if line_id is None:
                continue
            db_item = next(row for row in case_items if row["line_id"] == line_id)
            category = db_item["category"]
            if (
                item["reason_code"] not in {"UNKNOWN", "OTHER"}
                and not _reason_source_supports_code(item)
                and not (
                    category == "HOME_GOODS"
                    and item["reason_code"] == "NOT_SUITABLE"
                    and _home_goods_reason_is_source_supported(item, items, case_items)
                )
            ):
                reason_classification_mismatches.append(
                    (line_id, item["reason_code"])
                )
            if category not in CATEGORIES:
                manual_reasons.append(f"Категория {category} не описана в правилах.")
                continue
            if category == "HIGH_VALUE_ELECTRONICS":
                if db_item["price_rub"] >= 30000:
                    manual_reasons.append(
                        f"Цена дорогой электроники составляет {db_item['price_rub']} ₽ за единицу."
                    )
                else:
                    manual_reasons.append(
                        "Категория HIGH_VALUE_ELECTRONICS не соответствует цене ниже 30 000 ₽."
                    )
                damage = facts_by_scope.get((line_id, "item_damaged"), [])
                if "YES" in damage:
                    manual_reasons.append("Заявлено повреждение дорогой электроники.")
            if item["reason_code"] == "DAMAGE" or (
                item["reason_code"] == "OTHER"
                and not (
                    category == "HOME_GOODS"
                    and _home_goods_reason_is_source_supported(
                        item,
                        items,
                        case_items,
                    )
                )
            ):
                deferred_manual_reasons.append(
                    f"Основание {item['reason_code']} не покрыто достаточными автоматическими условиями категории {category}."
                )
            elif item["reason_code"] == "MALFUNCTION" and category != "KITCHEN_APPLIANCES":
                deferred_manual_reasons.append(
                    f"Для основания MALFUNCTION нет достаточного категорийного маршрута по {category}."
                )
            elif (
                category in {"PERSONAL_ELECTRONICS", "KITCHEN_APPLIANCES"}
                and "YES" in facts_by_scope.get((line_id, "item_damaged"), [])
            ):
                deferred_manual_reasons.append(
                    f"Повреждение категории {category} не определено как автоматическое основание."
                )
            if category == "HOME_GOODS":
                for key in ("item_damaged", "installation_traces"):
                    if "YES" in facts_by_scope.get((line_id, key), []):
                        manual_reasons.append(f"По правилу C-3 заявлено: {key}.")
            if category == "WEARABLE_ELECTRONICS":
                for key in (
                    "protective_elements_intact",
                    "set_complete",
                ):
                    if "NO" in facts_by_scope.get((line_id, key), []):
                        manual_reasons.append(f"Условия C-6 требуют оценки менеджера: {key}.")

    missing_facts, assessed_items = assess_required_facts(
        order,
        case_items,
        items,
        facts_by_scope,
        current_facts,
    )

    if missing_facts:
        blocking.extend(
            f"Не подтверждён обязательный факт {key} для позиции {line_id}."
            for line_id, key in missing_facts
        )
        _add_check(
            checks,
            "MANDATORY_FACTS",
            "INCOMPLETE",
            " ".join(blocking[-len(missing_facts):]),
        )
    elif not items or any(item["line_id"] is None for item in items):
        _add_check(checks, "MANDATORY_FACTS", "INCOMPLETE", "Не установлена товарная позиция.")
    else:
        _add_check(checks, "MANDATORY_FACTS", "PASS", "Обязательные категорийные факты установлены.")
    if not missing_facts:
        manual_reasons.extend(deferred_manual_reasons)

    try:
        applicable_rules = set()
        rule_applicability_warnings = []
        for entry in model["applied_rules"]:
            rule = entry["rule_id"]
            rule_applies = True
            category_match = RULE_CATEGORY.get(rule)
            if category_match is not None:
                matching_items = [
                    item for item in assessed_items if item["category"] == category_match
                ]
                if not matching_items:
                    raise ContractError(f"{rule} is not applicable to this case.")
                for fact_key in entry["fact_keys"]:
                    if fact_key != "condition_description" and (
                        category_match not in FACT_CATEGORIES.get(fact_key, set())
                        or not any(
                            fact["key"] == fact_key
                            and fact["item_line_id"] == item["item"]["line_id"]
                            for fact in model["facts"]
                            for item in matching_items
                        )
                    ):
                        raise ContractError(
                            f"{rule} does not apply to cited fact {fact_key}."
                        )
            elif rule == "P-1":
                eligible = any(
                    item["category"] in STANDARD_CATEGORIES
                    or (
                        item["category"] == "HIGH_VALUE_ELECTRONICS"
                        and item["db_item"]["price_rub"] < 30000
                        and item["facts"].get("item_damaged") != "YES"
                    )
                    for item in assessed_items
                )
                if not eligible:
                    raise ContractError("P-1 is not applicable to this case.")
            elif rule == "P-6" and not manual_reasons:
                if risk_applicability_warnings and not risk_applicability_unresolved:
                    rule_applies = False
                    rule_applicability_warnings.append(
                        "P-6 не применяется: все заявленные моделью риски "
                        "сервером признаны неприменимыми."
                    )
                else:
                    raise ContractError("P-6 is not applicable without an identified risk.")
            for fact_key in entry["fact_keys"]:
                if not any(fact["key"] == fact_key for fact in model["facts"]):
                    raise ContractError(f"{rule} references absent fact {fact_key}.")
            if rule_applies:
                applicable_rules.add(rule)
    except ContractError as exc:
        _add_check(checks, "RULE_APPLICABILITY", "FAIL", str(exc))
        blocking.append(str(exc))
        return _server_result(
            "REJECTED",
            analyzed_context_version,
            current_version,
            None,
            checks,
            blocking,
            checked_at,
        )
    _add_check(
        checks,
        "RULE_APPLICABILITY",
        "WARNING" if rule_applicability_warnings else "PASS",
        " ".join(rule_applicability_warnings)
        if rule_applicability_warnings
        else "Все указанные правила существуют и применимы.",
    )

    duplicate_lines, uncertain_history = _find_processed_matches(
        connection, order_number, expected_case_id, items
    )
    selected_lines = {item["line_id"] for item in items if item["line_id"] is not None}
    duplicate = bool(items) and all(
        item["line_id"] is not None and item["line_id"] in duplicate_lines
        for item in items
    )
    if duplicate_lines.intersection(selected_lines) and not duplicate:
        manual_reasons.append("Обработана только часть позиций обращения.")
    if uncertain_history:
        manual_reasons.extend(uncertain_history)
    if model["history_analysis"]["conclusion"] == "CONFIRMED_MATCH" and not duplicate:
        manual_reasons.append("Модель объявила дубль, который сервер не подтвердил.")
    if model["route"] == "DUPLICATE_OR_PROCESSED" and not duplicate:
        manual_reasons.append("Маршрут дубля нельзя подтвердить по данным сервера.")

    deadline_expired = False
    deadline_unknown = False
    expired_lines = set()
    deadline_messages = []
    for assessed in assessed_items:
        category = assessed["category"]
        db_item = assessed["db_item"]
        high_value_damage = facts_by_scope.get(
            (assessed["item"]["line_id"], "item_damaged"), []
        )
        applies = category in STANDARD_CATEGORIES or (
            category == "HIGH_VALUE_ELECTRONICS"
            and db_item["price_rub"] < 30000
            and "YES" not in high_value_damage
        )
        if not applies:
            continue
        delivered = _date_value(order["delivered_at"]) if order is not None else None
        opened = _date_value(case["opened_at"])
        if delivered is None or opened is None:
            deadline_unknown = True
            deadline_messages.append("Нельзя проверить срок: отсутствует или некорректна дата.")
            continue
        delta_days = (opened - delivered).days
        if delta_days < 0:
            deadline_unknown = True
            deadline_messages.append("Дата обращения предшествует доставке.")
        elif delta_days > 14:
            deadline_expired = True
            expired_lines.add(assessed["item"]["line_id"])
            deadline_messages.append(
                f"Срок P-1 истёк: прошло {delta_days} календарных дней после доставки."
            )
        else:
            deadline_messages.append(
                f"Срок P-1 соблюдён: прошло {delta_days} календарных дней после доставки."
            )
    if deadline_unknown:
        manual_reasons.extend(deadline_messages)
        _add_check(checks, "DEADLINE", "MANUAL_REVIEW", " ".join(deadline_messages))
    elif deadline_expired:
        _add_check(checks, "DEADLINE", "FAIL", " ".join(deadline_messages))
    elif deadline_messages:
        _add_check(checks, "DEADLINE", "PASS", " ".join(deadline_messages))
    else:
        _add_check(checks, "DEADLINE", "PASS", "Срок не влияет на обязательное решение для этой категории.")

    denial_reasons = []
    denial_lines = set(expired_lines)
    independent_denial_lines = set(expired_lines)
    if deadline_expired:
        denial_reasons.extend(deadline_messages)
    for assessed in assessed_items:
        item = assessed["item"]
        category = assessed["category"]
        values = assessed["facts"]
        if category == "APPAREL":
            failed = (
                values.get("worn_outside_tryon") == "YES"
                or values.get("tags_on_item") == "NO"
                or values.get("set_complete") == "NO"
            )
            if failed:
                denial_lines.add(item["line_id"])
                independent_denial_lines.add(item["line_id"])
                denial_reasons.append("Установлено несоответствие обязательным условиям C-1.")
        elif category == "PERSONAL_ELECTRONICS" and item["reason_code"] == "NOT_SUITABLE":
            failed = (
                values.get("connected_to_personal_device") == "YES"
                or values.get("used_as_intended") == "YES"
            )
            if failed:
                denial_lines.add(item["line_id"])
                denial_reasons.append(
                    "Установлено основание C-2 для отказа при причине NOT_SUITABLE."
                )
        elif category == "HOME_GOODS":
            failed = (
                values.get("item_damaged") == "YES"
                or values.get("installation_traces") == "YES"
                or values.get("set_complete") == "NO"
            )
            if failed:
                denial_lines.add(item["line_id"])
                independent_denial_lines.add(item["line_id"])
                denial_reasons.append("Установлено несоответствие обязательным условиям C-3.")
        elif (
            category == "WEARABLE_ELECTRONICS"
            and item["reason_code"] == "NOT_SUITABLE"
            and any(
                values.get(key) == "YES"
                for key in ("connected_to_phone", "account_created", "user_data_added")
            )
        ):
            denial_lines.add(item["line_id"])
            denial_reasons.append(
                "Установлено основание C-6 для отказа: устройство подключали, "
                "аккаунт создавали или пользовательские данные синхронизировали."
            )

    history_affects_reason = (
        bool(model["history_analysis"]["candidates"])
        or model["history_analysis"]["conclusion"] != "NONE_FOUND"
        or not model["history_analysis"]["checked"]
        or bool(uncertain_history)
        or bool(duplicate_lines)
        or (
            bool(reason_classification_mismatches)
            and _has_processed_history(connection, order_number, expected_case_id)
        )
    )
    for line_id, reason_code in reason_classification_mismatches:
        message = (
            f"Источник не подтверждает очевидное содержание основания {reason_code}."
        )
        independently_denied = line_id in independent_denial_lines
        if (
            independently_denied
            and not history_affects_reason
            and not conflicting_facts
            and not uncertain_item_match
        ):
            reason_classification_warnings.append(message)
        else:
            reason_classification_blockers.append(message)
            manual_reasons.append(message)

    if not denial_reasons and not missing_facts:
        for assessed in assessed_items:
            if assessed["category"] == "KITCHEN_APPLIANCES":
                manual_reasons.append(
                    "Правило C-5 проверяет историю и достаточность сведений, "
                    "но не задаёт достаточного критерия автоматического одобрения."
                )
    if denial_lines and len(assessed_items) > len(denial_lines):
        manual_reasons.append(
            "В обращении несколько товаров с разными результатами; нужен единый менеджерский разбор."
        )
    if manual_reasons:
        _add_check(checks, "MANUAL_REVIEW", "MANUAL_REVIEW", " ".join(dict.fromkeys(manual_reasons)))
    else:
        _add_check(checks, "MANUAL_REVIEW", "PASS", "Обязательных оснований ручной проверки не найдено.")

    if reason_classification_warnings or reason_classification_blockers:
        classification_status = (
            "MANUAL_REVIEW" if reason_classification_blockers else "WARNING"
        )
        classification_messages = (
            reason_classification_blockers + reason_classification_warnings
        )
        _add_check(
            checks,
            "REASON_CLASSIFICATION",
            classification_status,
            " ".join(dict.fromkeys(classification_messages)),
        )
    else:
        _add_check(
            checks,
            "REASON_CLASSIFICATION",
            "PASS",
            "Серверная проверка не выявила неподтверждённой классификации причины.",
        )

    if model["risks"]:
        if risk_applicability_unresolved:
            risk_status = "MANUAL_REVIEW"
            risk_message = (
                "Риски, применимость которых подтверждена или не установлена, "
                "сохранены для ручной оценки."
            )
        elif risk_applicability_warnings:
            risk_status = "WARNING"
            risk_message = " ".join(risk_applicability_warnings)
        else:
            risk_status = "PASS"
            risk_message = "Риски проверены по доверенным данным."
        _add_check(checks, "RISK_APPLICABILITY", risk_status, risk_message)
    else:
        _add_check(
            checks,
            "RISK_APPLICABILITY",
            "PASS",
            "Модель не заявила семантических рисков.",
        )

    if duplicate:
        _add_check(checks, "DUPLICATE_CHECK", "PASS", "Найдено точное совпадение обработанного основания.")
    elif uncertain_history:
        _add_check(checks, "DUPLICATE_CHECK", "MANUAL_REVIEW", " ".join(uncertain_history))
    else:
        _add_check(checks, "DUPLICATE_CHECK", "PASS", "Подтверждённого дубля не найдено.")
    if duplicate:
        effective_route = "DUPLICATE_OR_PROCESSED"
    elif manual_reasons:
        effective_route = "MANUAL_REVIEW"
    elif missing_facts or not items or any(item["line_id"] is None for item in items):
        effective_route = "NEED_MORE_INFORMATION"
    elif denial_reasons:
        effective_route = "RECOMMEND_DENY"
    elif assessed_items and all(
        item["category"] in CATEGORIES and item["item"]["reason_code"] != "UNKNOWN"
        for item in assessed_items
    ):
        effective_route = "RECOMMEND_APPROVE"
    else:
        effective_route = "MANUAL_REVIEW"
        manual_reasons.append("Применимые правила не позволяют определить маршрут достоверно.")

    route_errors = []
    actual_missing = set(missing_facts)
    reported_missing = {
        (entry["item_line_id"], entry["field"])
        for entry in model["missing_information"]
    }
    if reported_missing - actual_missing:
        route_errors.append("Модель указала сведения, которые сервер не считает обязательными.")
    if effective_route == "NEED_MORE_INFORMATION":
        if actual_missing - reported_missing:
            route_errors.append("Модель не перечислила все обязательные недостающие поля.")
        elif (
            model["route"] == effective_route
            and len(model["questions_for_customer"])
            != len(reported_missing & actual_missing)
        ):
            route_errors.append("Вопросы клиенту должны соответствовать только отсутствующим полям.")
    elif model["route"] == effective_route and model["questions_for_customer"]:
        route_errors.append("Вопросы клиенту указаны, хотя модель не запросила информацию.")
    blocking.extend(route_errors)
    blocking.extend(
        reason
        for reason in manual_reasons + denial_reasons
        if reason not in blocking
    )

    if effective_route == "NEED_MORE_INFORMATION":
        _add_check(
            checks,
            "ROUTE_PRIORITY",
            "INCOMPLETE",
            "По приоритету требуется запросить недостающие сведения.",
        )
    elif effective_route == "MANUAL_REVIEW":
        _add_check(checks, "ROUTE_PRIORITY", "MANUAL_REVIEW", "Приоритет имеет ручное рассмотрение.")
    elif effective_route == "RECOMMEND_DENY":
        _add_check(checks, "ROUTE_PRIORITY", "FAIL", "Установлено допустимое основание отказа.")
    elif effective_route == "DUPLICATE_OR_PROCESSED":
        _add_check(checks, "ROUTE_PRIORITY", "PASS", "Подтверждённый дубль имеет наивысший приоритет.")
    else:
        _add_check(checks, "ROUTE_PRIORITY", "PASS", "Условия для рекомендации проверены.")

    if model["route"] == effective_route:
        _add_check(
            checks,
            "ROUTE_COMPARISON",
            "PASS",
            f"Рекомендация модели совпадает с серверной рекомендацией {effective_route}.",
        )
    else:
        if effective_route == "DUPLICATE_OR_PROCESSED":
            comparison_basis = [
                "Сервер подтвердил совпадение обработанного основания по заказу, товару и причине."
            ]
        elif effective_route == "MANUAL_REVIEW":
            comparison_basis = list(dict.fromkeys(manual_reasons))
        elif effective_route == "NEED_MORE_INFORMATION":
            comparison_basis = [
                f"Не подтверждён обязательный факт {key} для позиции {line_id}."
                for line_id, key in missing_facts
            ]
        elif effective_route == "RECOMMEND_DENY":
            comparison_basis = list(dict.fromkeys(denial_reasons))
        else:
            comparison_basis = [
                "Обязательные сведения подтверждены; серверные проверки не выявили оснований для более строгого маршрута."
            ]
        if not comparison_basis:
            comparison_basis = [
                "Основания серверного маршрута приведены в результатах обязательных проверок."
            ]
        _add_check(
            checks,
            "ROUTE_COMPARISON",
            "DISAGREEMENT",
            (
                f"Модель предложила {model['route']}; серверная рекомендация — "
                f"{effective_route}. Основание сервера: {' '.join(comparison_basis)}"
            ),
        )

    if route_errors:
        status = "REJECTED"
    elif effective_route == "NEED_MORE_INFORMATION":
        status = "NEED_INFORMATION"
    elif effective_route == "MANUAL_REVIEW":
        status = "MANUAL_REVIEW_REQUIRED"
    else:
        status = "PASS"

    return _server_result(
        status,
        analyzed_context_version,
        current_version,
        effective_route,
        checks,
        list(dict.fromkeys(blocking)),
        checked_at,
    )
