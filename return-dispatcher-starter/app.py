import json
import sqlite3

from flask import Flask, current_app, g, jsonify, render_template, request, session

from config import Config
from database import DATABASE_PATH, connect_database
from ai_client import AIClientError, YandexAIClient, prepare_analysis_context
from analysis_contract import assemble_full_response
from workflow import (
    TERMINAL_STATES,
    WorkflowError,
    add_customer_message,
    correct_fact,
    record_analysis_result,
    record_analysis_error,
    record_action_error,
    submit_decision,
)


CUSTOMER = "CUSTOMER"
MANAGER = "MANAGER"
ROLES = {CUSTOMER, MANAGER}

CASE_FIELDS = (
    "case_id",
    "status",
    "opened_at",
    "channel",
    "sender_name",
    "order_number",
    "subject",
    "context_version",
)

CLIENT_STATUS_LABELS = {
    "OPEN": "Обращение принято",
    "AWAITING_DECISION": "Обращение на рассмотрении",
    "AWAITING_INFORMATION": "Ожидается ваш ответ",
    "UNDER_MANUAL_REVIEW": "Обращение на рассмотрении",
    "RETURN_AUTHORIZED": "Решение принято",
    "RETURN_DENIED": "Решение принято",
    "CLOSED_DUPLICATE": "Обращение завершено",
}


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_object(Config)
    app.config["DATABASE_PATH"] = str(DATABASE_PATH)
    if test_config:
        app.config.update(test_config)

    @app.teardown_appcontext
    def close_database(_error=None):
        connection = g.pop("database", None)
        if connection is not None:
            connection.close()

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/session")
    def get_session_role():
        role = _session_role()
        return jsonify(
            {
                "role": role,
                "customer_case_bound": (
                    role == CUSTOMER and bool(session.get("customer_case_id"))
                ),
                "authentication": "educational-role-switch-only",
            }
        )

    @app.post("/api/session/role")
    def set_session_role():
        # This public toggle simulates roles; it is not an authentication boundary.
        if not request.is_json:
            return _bad_request("expected_json")
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or set(payload) != {"role"}:
            return _bad_request("expected_only_role")
        role = payload.get("role")
        if not isinstance(role, str) or role not in ROLES:
            return _bad_request("unknown_role")

        customer_case_id = None
        if role == CUSTOMER:
            configured_case_id = current_app.config.get("CUSTOMER_DEMO_CASE_ID")
            if not isinstance(configured_case_id, str) or not configured_case_id:
                return _service_unavailable("customer_demo_case_not_configured")
            case = get_database().execute(
                "SELECT case_id FROM cases WHERE case_id = ?",
                (configured_case_id,),
            ).fetchone()
            if case is None:
                return _service_unavailable("customer_demo_case_not_found")
            customer_case_id = case["case_id"]

        session.clear()
        session["role"] = role
        if role == CUSTOMER:
            session["customer_case_id"] = customer_case_id
        return jsonify({"role": role, "customer_case_bound": role == CUSTOMER})

    @app.get("/api/cases")
    def list_cases():
        if _session_role() != MANAGER:
            return _forbidden()
        rows = get_database().execute(
            """
            SELECT case_id, status, opened_at, subject, order_number
            FROM cases
            ORDER BY opened_at, case_id
            """
        ).fetchall()
        return jsonify(
            {
                "cases": [
                    {
                        "case_id": row["case_id"],
                        "status": row["status"],
                        "opened_at": row["opened_at"],
                        "subject": row["subject"],
                        "order_number": row["order_number"],
                    }
                    for row in rows
                ]
            }
        )

    @app.get("/api/cases/<case_id>")
    def get_case(case_id):
        role = _session_role()
        if role not in ROLES:
            return _forbidden()
        if role == CUSTOMER and session.get("customer_case_id") != case_id:
            return _not_found()

        connection = get_database()
        case_row = connection.execute(
            """
            SELECT case_id, status, opened_at, channel, sender_name,
                   order_number, subject, context_version
            FROM cases
            WHERE case_id = ?
            """,
            (case_id,),
        ).fetchone()
        if case_row is None:
            return _not_found()

        if role == CUSTOMER:
            return jsonify(_customer_case(connection, case_row))
        return jsonify(_manager_case(connection, case_row))

    @app.get("/api/cases/me")
    def get_customer_case():
        if _session_role() != CUSTOMER:
            return _forbidden()
        case_id = session.get("customer_case_id")
        if not isinstance(case_id, str):
            return _forbidden()
        case_row = get_database().execute(
            """
            SELECT case_id, status, opened_at, channel, sender_name,
                   order_number, subject, context_version
            FROM cases
            WHERE case_id = ?
            """,
            (case_id,),
        ).fetchone()
        if case_row is None:
            return _not_found()
        return jsonify(_customer_case(get_database(), case_row))

    @app.post("/api/cases/<case_id>/analysis")
    def start_analysis(case_id):
        if _session_role() != MANAGER:
            return _forbidden()
        try:
            connection = get_database()
            context = _load_analysis_context(connection, case_id)
            safe_context, excerpt_catalog = prepare_analysis_context(context)
            model_claims = YandexAIClient(current_app.config).analyze(
                context,
                prepared_context=safe_context,
            )
            model_response = assemble_full_response(
                connection,
                context,
                model_claims,
                excerpt_catalog,
            )
        except WorkflowError as exc:
            record_action_error(get_database(), case_id, actor=MANAGER, error_code=exc.code)
            return _workflow_error(exc)
        except AIClientError as exc:
            try:
                run_id = record_analysis_error(
                    get_database(),
                    case_id,
                    actor=MANAGER,
                    error_code=exc.code,
                    diagnostic=exc.diagnostic,
                )
            except WorkflowError as workflow_error:
                return _workflow_error(workflow_error)
            current_app.logger.warning("AI analysis failed with code %s", exc.code)
            return jsonify(
                {
                    "error": "analysis_provider_unavailable",
                    "code": exc.code,
                    "message": "Внешний анализ не выполнен. Проверьте конфигурацию или повторите запуск.",
                    "run_id": run_id,
                }
            ), exc.http_status

        try:
            return jsonify(
                record_analysis_result(
                    connection,
                    case_id=case_id,
                    context_version=context["context_version"],
                    model_response=model_response,
                    actor=MANAGER,
                )
            )
        except WorkflowError as exc:
            if exc.code == "stale_context":
                try:
                    run_id = record_analysis_error(
                        connection,
                        case_id,
                        actor=MANAGER,
                        error_code="stale_context",
                    )
                except WorkflowError as workflow_error:
                    return _workflow_error(workflow_error)
                return jsonify(
                    {
                        "error": "stale_context",
                        "message": "Контекст изменился во время анализа. Запустите анализ повторно.",
                        "run_id": run_id,
                    }
                ), 409
            record_action_error(connection, case_id, actor=MANAGER, error_code=exc.code)
            return _workflow_error(exc)

    @app.post("/api/cases/<case_id>/decisions")
    def decide_case(case_id):
        if _session_role() != MANAGER:
            return _forbidden()
        payload = _strict_json(
            ("analysis_run_id", "selected_route", "reason"),
        )
        if payload is None:
            record_action_error(
                get_database(), case_id, actor=MANAGER, error_code="invalid_decision_payload"
            )
            return _bad_request("invalid_decision_payload")
        try:
            result = submit_decision(
                get_database(),
                case_id=case_id,
                analysis_run_id=payload["analysis_run_id"],
                selected_route=payload["selected_route"],
                manager_id=MANAGER,
                reason=payload["reason"],
            )
        except WorkflowError as exc:
            record_action_error(get_database(), case_id, actor=MANAGER, error_code=exc.code)
            return _workflow_error(exc)
        except sqlite3.Error:
            current_app.logger.exception("Decision transaction failed for case %s", case_id)
            record_action_error(
                get_database(), case_id, actor=MANAGER, error_code="decision_transaction_failed"
            )
            return _service_unavailable("decision_transaction_failed")
        return jsonify(result)

    @app.post("/api/cases/<case_id>/facts")
    def update_case_fact(case_id):
        if _session_role() != MANAGER:
            return _forbidden()
        payload = _strict_json(("item_line_id", "fact_key", "value", "reason"))
        if payload is None:
            record_action_error(
                get_database(), case_id, actor=MANAGER, error_code="invalid_fact_payload"
            )
            return _bad_request("invalid_fact_payload")
        try:
            result = correct_fact(
                get_database(),
                case_id=case_id,
                item_line_id=payload["item_line_id"],
                fact_key=payload["fact_key"],
                value=payload["value"],
                reason=payload["reason"],
                manager_id=MANAGER,
            )
        except WorkflowError as exc:
            record_action_error(get_database(), case_id, actor=MANAGER, error_code=exc.code)
            return _workflow_error(exc)
        return jsonify(result)

    @app.post("/api/cases/<case_id>/messages")
    def add_case_message(case_id):
        if _session_role() != CUSTOMER:
            return _forbidden()
        if session.get("customer_case_id") != case_id:
            return _not_found()
        payload = _strict_json(("body",))
        if payload is None:
            return _bad_request("invalid_message_payload")
        try:
            result = add_customer_message(
                get_database(),
                case_id=case_id,
                body=payload["body"],
            )
        except WorkflowError as exc:
            return _workflow_error(exc)
        return jsonify(result), 201

    return app


def get_database():
    if "database" not in g:
        g.database = connect_database(current_app.config["DATABASE_PATH"])
    return g.database


def _load_analysis_context(connection, case_id):
    case = connection.execute(
        """
        SELECT case_id, status, opened_at, sender_name, order_number, subject,
               context_version
        FROM cases WHERE case_id = ?
        """,
        (case_id,),
    ).fetchone()
    if case is None:
        raise WorkflowError("not_found", "Обращение не найдено.", 404)
    if case["status"] in TERMINAL_STATES:
        raise WorkflowError("case_closed", "Завершённое обращение нельзя анализировать.", 409)
    if case["status"] == "AWAITING_INFORMATION":
        raise WorkflowError(
            "information_pending",
            "Сначала дождитесь ответа клиента на уточняющий вопрос.",
            409,
        )

    messages = _fetch_rows(
        connection,
        """
        SELECT id, author_role, body, created_at, source
        FROM case_messages
        WHERE case_id = ?
        ORDER BY created_at, id
        """,
        (case_id,),
    )
    order = None
    history = []
    current_facts = _fetch_rows(
        connection,
        """
        SELECT item_line_id, fact_key, value_type, value, source_kind
        FROM case_facts
        WHERE case_id = ? AND is_current = 1
        ORDER BY item_line_id, fact_key
        """,
        (case_id,),
    )
    if case["order_number"] is not None:
        order_row = connection.execute(
            """
            SELECT created_at, delivered_at, status
            FROM orders WHERE order_number = ?
            """,
            (case["order_number"],),
        ).fetchone()
        if order_row is not None:
            order = {key: order_row[key] for key in order_row.keys()}
            order["items"] = _fetch_rows(
                connection,
                """
                SELECT line_id, sku, name, category, quantity, price_rub
                FROM order_items
                WHERE order_number = ?
                ORDER BY line_id
                """,
                (case["order_number"],),
            )
        history = _fetch_rows(
            connection,
            """
            SELECT record_id, item_line_id, reason_code, reason_detail,
                   status, opened_at, closed_at
            FROM return_history
            WHERE order_number = ?
            ORDER BY opened_at, record_id
            """,
            (case["order_number"],),
        )

    return {
        "case_id": case["case_id"],
        "context_version": case["context_version"],
        "opened_at": case["opened_at"],
        "sender_name": case["sender_name"],
        "order_number": case["order_number"],
        "subject": case["subject"],
        "messages": messages,
        "order": order,
        "current_facts": current_facts,
        "return_history": history,
    }


def _session_role():
    role = session.get("role")
    return role if isinstance(role, str) and role in ROLES else None


def _customer_case(connection, case_row):
    case = {
        "case_id": case_row["case_id"],
        "subject": case_row["subject"],
        "opened_at": case_row["opened_at"],
        "status": CLIENT_STATUS_LABELS.get(case_row["status"], "Обращение на рассмотрении"),
    }

    order = None
    if case_row["order_number"] is not None:
        order_row = connection.execute(
            "SELECT order_number, delivered_at FROM orders WHERE order_number = ?",
            (case_row["order_number"],),
        ).fetchone()
        if order_row is not None:
            item_rows = connection.execute(
                """
                SELECT line_id, name, quantity
                FROM order_items
                WHERE order_number = ?
                ORDER BY line_id
                """,
                (case_row["order_number"],),
            ).fetchall()
            order = {
                "order_number": order_row["order_number"],
                "delivered_at": order_row["delivered_at"],
                "items": [
                    {
                        "line_id": row["line_id"],
                        "name": row["name"],
                        "quantity": row["quantity"],
                    }
                    for row in item_rows
                ],
            }

    # MANAGER_DIALOG records represent messages already published to the customer.
    message_rows = connection.execute(
        """
        SELECT id, author_role, body, created_at
        FROM case_messages
        WHERE case_id = ?
          AND (
              (author_role = 'CUSTOMER' AND source IN ('INITIAL_EMAIL', 'CLIENT_PAGE'))
              OR (author_role = 'MANAGER' AND source = 'MANAGER_DIALOG')
          )
        ORDER BY created_at, id
        """,
        (case_row["case_id"],),
    ).fetchall()

    return {
        "view": CUSTOMER,
        "case": case,
        "order": order,
        "messages": [
            {
                "id": row["id"],
                "author_role": row["author_role"],
                "body": row["body"],
                "created_at": row["created_at"],
            }
            for row in message_rows
        ],
    }


def _manager_case(connection, case_row):
    case = {field: case_row[field] for field in CASE_FIELDS}
    order = None
    items = []
    if case_row["order_number"] is not None:
        order_row = connection.execute(
            """
            SELECT order_number, customer_name, created_at, delivered_at,
                   status, delivery_city
            FROM orders
            WHERE order_number = ?
            """,
            (case_row["order_number"],),
        ).fetchone()
        if order_row is not None:
            order = {key: order_row[key] for key in order_row.keys()}
            item_rows = connection.execute(
                """
                SELECT line_id, sku, name, category, quantity, price_rub
                FROM order_items
                WHERE order_number = ?
                ORDER BY line_id
                """,
                (case_row["order_number"],),
            ).fetchall()
            items = [
                {key: row[key] for key in row.keys()}
                for row in item_rows
            ]

    messages = _fetch_rows(
        connection,
        """
        SELECT id, author_role, body, created_at, source
        FROM case_messages
        WHERE case_id = ?
        ORDER BY created_at, id
        """,
        (case_row["case_id"],),
    )
    history = []
    if case_row["order_number"] is not None:
        history = _fetch_rows(
            connection,
            """
            SELECT record_id, order_number, item_line_id, reason_code,
                   reason_detail, status, authorization_reference, opened_at, closed_at
            FROM return_history
            WHERE order_number = ?
            ORDER BY opened_at, record_id
            """,
            (case_row["order_number"],),
        )

    facts = _fetch_rows(
        connection,
        """
        SELECT id, item_line_id, fact_key, value_type, value, source_kind,
               source_ref, source_field, source_quote, is_current, created_at
        FROM case_facts
        WHERE case_id = ?
        ORDER BY id
        """,
        (case_row["case_id"],),
    )
    fact_history = _fetch_rows(
        connection,
        """
        SELECT id, fact_id, old_item_line_id, new_item_line_id,
               old_value, new_value, changed_by, changed_at
        FROM case_fact_history
        WHERE case_id = ?
        ORDER BY changed_at, id
        """,
        (case_row["case_id"],),
    )
    analysis_runs = _fetch_rows(
        connection,
        """
        SELECT run_id, context_version, policy_version, model_result_json,
               server_validation_json, status, error, created_at
        FROM analysis_runs
        WHERE case_id = ?
        ORDER BY created_at, run_id
        """,
        (case_row["case_id"],),
    )
    for run in analysis_runs:
        for field in ("model_result_json", "server_validation_json"):
            if run[field] is not None:
                try:
                    run[field] = json.loads(run[field])
                except json.JSONDecodeError:
                    run[field] = None
    decisions = _fetch_rows(
        connection,
        """
        SELECT decision_id, manager_id, action, original_route, selected_route,
               reason, context_version, created_at, analysis_run_id
        FROM manager_decisions
        WHERE case_id = ?
        ORDER BY created_at, decision_id
        """,
        (case_row["case_id"],),
    )
    audit_events = _fetch_rows(
        connection,
        """
        SELECT id, occurred_at, actor, action, details_json,
               context_version_before, context_version_after
        FROM audit_log
        WHERE case_id = ?
        ORDER BY occurred_at, id
        """,
        (case_row["case_id"],),
    )
    authorizations = _fetch_rows(
        connection,
        """
        SELECT authorization_id, created_at
        FROM return_authorizations
        WHERE case_id = ?
        ORDER BY created_at, authorization_id
        """,
        (case_row["case_id"],),
    )
    for authorization in authorizations:
        authorization["items"] = _fetch_rows(
            connection,
            """
            SELECT order_number, line_id, reason_code, reason_key
            FROM return_authorization_items
            WHERE authorization_id = ?
            ORDER BY order_number, line_id
            """,
            (authorization["authorization_id"],),
        )

    return {
        "view": MANAGER,
        "case": case,
        "order": order,
        "items": items,
        "messages": messages,
        "return_history": history,
        "facts": facts,
        "fact_history": fact_history,
        "analysis_runs": analysis_runs,
        "manager_decisions": decisions,
        "return_authorizations": authorizations,
        "audit_log": audit_events,
    }


def _fetch_rows(connection, query, parameters=()):
    return [
        {key: row[key] for key in row.keys()}
        for row in connection.execute(query, parameters).fetchall()
    ]


def _bad_request(error):
    return jsonify({"error": error}), 400


def _forbidden():
    return jsonify({"error": "forbidden"}), 403


def _not_found():
    return jsonify({"error": "not_found"}), 404


def _service_unavailable(error):
    return jsonify({"error": error}), 503


def _strict_json(expected_fields):
    if not request.is_json:
        return None
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or set(payload) != set(expected_fields):
        return None
    return payload


def _workflow_error(error):
    if error.status_code >= 500:
        return _service_unavailable(error.code)
    return jsonify({"error": error.code, "message": str(error)}), error.status_code


app = create_app()


if __name__ == "__main__":
    app.run(
        host=app.config["HOST"],
        port=app.config["PORT"],
        debug=app.config["DEBUG"],
    )
