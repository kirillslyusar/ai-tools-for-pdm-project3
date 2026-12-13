import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATABASE_PATH = DATA_DIR / "runtime" / "returns.sqlite3"

TABLES = (
    "orders",
    "order_items",
    "cases",
    "case_messages",
    "case_facts",
    "case_fact_history",
    "return_history",
    "analysis_runs",
    "manager_decisions",
    "return_authorizations",
    "return_authorization_items",
    "audit_log",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    order_number TEXT PRIMARY KEY NOT NULL,
    customer_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    delivered_at TEXT,
    status TEXT NOT NULL,
    delivery_city TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS order_items (
    order_number TEXT NOT NULL,
    line_id TEXT NOT NULL,
    sku TEXT NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    price_rub INTEGER NOT NULL CHECK (price_rub >= 0),
    PRIMARY KEY (order_number, line_id),
    FOREIGN KEY (order_number) REFERENCES orders(order_number)
);

CREATE TABLE IF NOT EXISTS cases (
    case_id TEXT PRIMARY KEY NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN (
            'OPEN',
            'AWAITING_DECISION',
            'AWAITING_INFORMATION',
            'UNDER_MANUAL_REVIEW',
            'RETURN_AUTHORIZED',
            'RETURN_DENIED',
            'CLOSED_DUPLICATE'
        )
    ),
    opened_at TEXT NOT NULL,
    channel TEXT NOT NULL,
    sender_name TEXT NOT NULL,
    order_number TEXT,
    subject TEXT NOT NULL,
    context_version INTEGER NOT NULL DEFAULT 1 CHECK (context_version >= 1),
    FOREIGN KEY (order_number) REFERENCES orders(order_number)
);

CREATE TABLE IF NOT EXISTS case_messages (
    id INTEGER PRIMARY KEY,
    case_id TEXT NOT NULL,
    author_role TEXT NOT NULL CHECK (author_role IN ('CUSTOMER', 'MANAGER')),
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    source TEXT NOT NULL CHECK (
        source IN ('INITIAL_EMAIL', 'CLIENT_PAGE', 'MANAGER_DIALOG')
    ),
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS one_initial_email_per_case
    ON case_messages(case_id)
    WHERE source = 'INITIAL_EMAIL';

CREATE TABLE IF NOT EXISTS case_facts (
    id INTEGER PRIMARY KEY,
    case_id TEXT NOT NULL,
    item_line_id TEXT,
    fact_key TEXT NOT NULL CHECK (length(trim(fact_key)) > 0),
    value_type TEXT NOT NULL CHECK (value_type IN ('STRING', 'ENUM')),
    value TEXT,
    source_kind TEXT,
    source_ref TEXT,
    source_field TEXT,
    source_quote TEXT,
    is_current INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0, 1)),
    created_at TEXT NOT NULL,
    UNIQUE (case_id, id),
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS one_current_fact_per_scope
    ON case_facts(case_id, COALESCE(item_line_id, ''), fact_key)
    WHERE is_current = 1;

CREATE TRIGGER IF NOT EXISTS case_facts_item_must_belong_to_case_insert
BEFORE INSERT ON case_facts
WHEN NEW.item_line_id IS NOT NULL
 AND NOT EXISTS (
    SELECT 1
    FROM cases AS c
    JOIN order_items AS oi ON oi.order_number = c.order_number
    WHERE c.case_id = NEW.case_id
      AND oi.line_id = NEW.item_line_id
 )
BEGIN
    SELECT RAISE(ABORT, 'Fact item_line_id does not belong to the case order');
END;

CREATE TRIGGER IF NOT EXISTS case_facts_item_must_belong_to_case_update
BEFORE UPDATE OF case_id, item_line_id ON case_facts
WHEN NEW.item_line_id IS NOT NULL
 AND NOT EXISTS (
    SELECT 1
    FROM cases AS c
    JOIN order_items AS oi ON oi.order_number = c.order_number
    WHERE c.case_id = NEW.case_id
      AND oi.line_id = NEW.item_line_id
 )
BEGIN
    SELECT RAISE(ABORT, 'Fact item_line_id does not belong to the case order');
END;

CREATE TABLE IF NOT EXISTS case_fact_history (
    id INTEGER PRIMARY KEY,
    case_id TEXT NOT NULL,
    fact_id INTEGER NOT NULL,
    old_item_line_id TEXT,
    new_item_line_id TEXT,
    old_value TEXT,
    new_value TEXT,
    changed_by TEXT NOT NULL,
    changed_at TEXT NOT NULL,
    FOREIGN KEY (case_id, fact_id) REFERENCES case_facts(case_id, id)
);

CREATE TABLE IF NOT EXISTS return_history (
    record_id TEXT PRIMARY KEY NOT NULL,
    order_number TEXT NOT NULL,
    item_line_id TEXT,
    reason_code TEXT NOT NULL,
    reason_detail TEXT NOT NULL,
    status TEXT NOT NULL,
    authorization_reference TEXT,
    opened_at TEXT NOT NULL,
    closed_at TEXT,
    FOREIGN KEY (order_number) REFERENCES orders(order_number)
);

CREATE TABLE IF NOT EXISTS analysis_runs (
    run_id TEXT PRIMARY KEY NOT NULL,
    case_id TEXT NOT NULL,
    context_version INTEGER NOT NULL CHECK (context_version >= 1),
    policy_version TEXT,
    model_result_json TEXT,
    server_validation_json TEXT,
    status TEXT NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE TABLE IF NOT EXISTS manager_decisions (
    decision_id TEXT PRIMARY KEY NOT NULL,
    case_id TEXT NOT NULL,
    manager_id TEXT NOT NULL,
    action TEXT NOT NULL,
    original_route TEXT,
    selected_route TEXT NOT NULL,
    reason TEXT,
    context_version INTEGER NOT NULL CHECK (context_version >= 1),
    created_at TEXT NOT NULL,
    analysis_run_id TEXT,
    FOREIGN KEY (case_id) REFERENCES cases(case_id),
    FOREIGN KEY (analysis_run_id) REFERENCES analysis_runs(run_id)
);

CREATE TABLE IF NOT EXISTS return_authorizations (
    authorization_id TEXT PRIMARY KEY NOT NULL,
    case_id TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE TABLE IF NOT EXISTS return_authorization_items (
    authorization_id TEXT NOT NULL,
    order_number TEXT NOT NULL,
    line_id TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    reason_key TEXT NOT NULL CHECK (length(trim(reason_key)) > 0),
    PRIMARY KEY (authorization_id, order_number, line_id),
    UNIQUE (order_number, line_id, reason_code, reason_key),
    FOREIGN KEY (authorization_id)
        REFERENCES return_authorizations(authorization_id),
    FOREIGN KEY (order_number, line_id)
        REFERENCES order_items(order_number, line_id)
);

CREATE TRIGGER IF NOT EXISTS authorization_item_must_match_case_order
BEFORE INSERT ON return_authorization_items
WHEN NOT EXISTS (
    SELECT 1
    FROM return_authorizations AS ra
    JOIN cases AS c ON c.case_id = ra.case_id
    WHERE ra.authorization_id = NEW.authorization_id
      AND c.order_number = NEW.order_number
)
BEGIN
    SELECT RAISE(ABORT, 'Authorization item does not belong to the case order');
END;

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    occurred_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    case_id TEXT,
    details_json TEXT,
    context_version_before INTEGER,
    context_version_after INTEGER,
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);
"""

RESET_DELETE_ORDER = (
    "return_authorization_items",
    "return_authorizations",
    "manager_decisions",
    "analysis_runs",
    "case_fact_history",
    "case_facts",
    "audit_log",
    "case_messages",
    "return_history",
    "cases",
    "order_items",
    "orders",
)


class ImportDataError(ValueError):
    """Raised when source data is missing, malformed, or internally inconsistent."""


class ResetConfirmationRequired(ValueError):
    """Raised when reset is requested without explicit confirmation."""


def connect_database(database_path=DATABASE_PATH):
    path = Path(database_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    enabled = connection.execute("PRAGMA foreign_keys").fetchone()[0]
    if enabled != 1:
        connection.close()
        raise sqlite3.DatabaseError("SQLite foreign key enforcement could not be enabled.")
    return connection


def initialize_schema(connection):
    connection.executescript(SCHEMA)


def _read_json(path, collection_name):
    try:
        content = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ImportDataError(f"Cannot read source file {path}: {exc}") from exc
    try:
        document = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ImportDataError(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(document, dict) or not isinstance(document.get(collection_name), list):
        raise ImportDataError(f"{path} must contain a '{collection_name}' array.")
    return document[collection_name]


def _require_fields(row, fields, source_name):
    if not isinstance(row, dict):
        raise ImportDataError(f"Each entry in {source_name} must be a JSON object.")
    missing = [field for field in fields if field not in row]
    if missing:
        raise ImportDataError(
            f"Missing {', '.join(missing)} in {source_name} entry."
        )


def _require_text(value, field, source_name):
    if not isinstance(value, str) or not value.strip():
        raise ImportDataError(f"{field} in {source_name} must be a non-empty string.")


def load_seed_data(data_directory=DATA_DIR):
    data_directory = Path(data_directory)
    orders = _read_json(data_directory / "orders.json", "orders")
    cases = _read_json(data_directory / "open-cases.json", "cases")
    history = _read_json(data_directory / "return-history.json", "history")

    order_ids = set()
    item_keys = set()
    for order in orders:
        _require_fields(
            order,
            (
                "order_number",
                "customer_name",
                "created_at",
                "delivered_at",
                "status",
                "delivery_city",
                "items",
            ),
            "orders.json",
        )
        _require_text(order["order_number"], "order_number", "orders.json")
        if order["order_number"] in order_ids:
            raise ImportDataError(f"Duplicate order_number: {order['order_number']}")
        order_ids.add(order["order_number"])
        for field in ("customer_name", "created_at", "status", "delivery_city"):
            _require_text(order[field], field, order["order_number"])
        if order["delivered_at"] is not None and not isinstance(order["delivered_at"], str):
            raise ImportDataError(
                f"delivered_at in order {order['order_number']} must be text or null."
            )
        if not isinstance(order["items"], list):
            raise ImportDataError(f"items for order {order['order_number']} must be an array.")
        for item in order["items"]:
            _require_fields(
                item,
                ("line_id", "sku", "name", "category", "quantity", "price_rub"),
                f"items in order {order['order_number']}",
            )
            _require_text(item["line_id"], "line_id", order["order_number"])
            key = (order["order_number"], item["line_id"])
            if key in item_keys:
                raise ImportDataError(f"Duplicate order item key: {key}")
            item_keys.add(key)
            for field in ("sku", "name", "category"):
                _require_text(item[field], field, order["order_number"])
            if (
                isinstance(item["quantity"], bool)
                or not isinstance(item["quantity"], int)
                or item["quantity"] <= 0
            ):
                raise ImportDataError(f"Invalid quantity for order item {key}.")
            if (
                isinstance(item["price_rub"], bool)
                or not isinstance(item["price_rub"], int)
                or item["price_rub"] < 0
            ):
                raise ImportDataError(f"Invalid price_rub for order item {key}.")

    case_ids = set()
    for case in cases:
        _require_fields(
            case,
            (
                "case_id",
                "status",
                "opened_at",
                "channel",
                "sender_name",
                "subject",
                "letter",
            ),
            "open-cases.json",
        )
        _require_text(case["case_id"], "case_id", "open-cases.json")
        if case["case_id"] in case_ids:
            raise ImportDataError(f"Duplicate case_id: {case['case_id']}")
        case_ids.add(case["case_id"])
        case_order_number = case.get("order_number")
        if case_order_number is not None:
            _require_text(case_order_number, "order_number", case["case_id"])
            if case_order_number not in order_ids:
                raise ImportDataError(
                    f"Case {case['case_id']} references unknown order {case_order_number}."
                )
        for field in ("status", "opened_at", "channel", "sender_name", "subject", "letter"):
            _require_text(case[field], field, case["case_id"])

    history_ids = set()
    for record in history:
        _require_fields(
            record,
            (
                "record_id",
                "order_number",
                "opened_at",
                "closed_at",
                "status",
                "reason_code",
                "summary",
                "authorization_reference",
            ),
            "return-history.json",
        )
        _require_text(record["record_id"], "record_id", "return-history.json")
        if record["record_id"] in history_ids:
            raise ImportDataError(f"Duplicate history record_id: {record['record_id']}")
        history_ids.add(record["record_id"])
        _require_text(record["order_number"], "order_number", record["record_id"])
        if record["order_number"] not in order_ids:
            raise ImportDataError(
                f"History record {record['record_id']} references "
                f"unknown order {record['order_number']}."
            )
        for field in ("opened_at", "status", "reason_code", "summary"):
            _require_text(record[field], field, record["record_id"])
        if record["closed_at"] is not None and not isinstance(record["closed_at"], str):
            raise ImportDataError(f"closed_at in {record['record_id']} must be text or null.")
        if (
            record["authorization_reference"] is not None
            and not isinstance(record["authorization_reference"], str)
        ):
            raise ImportDataError(
                f"authorization_reference in {record['record_id']} must be text or null."
            )

    return orders, cases, history


def _insert_immutable(connection, table, columns, values, key_columns, key_values, label):
    selected_columns = ", ".join(columns)
    if isinstance(key_columns, str):
        key_columns = (key_columns,)
    if not isinstance(key_values, tuple):
        key_values = (key_values,)
    where_clause = " AND ".join(f"{column} = ?" for column in key_columns)
    existing = connection.execute(
        f"SELECT {selected_columns} FROM {table} WHERE {where_clause}",
        key_values,
    ).fetchone()
    expected = dict(zip(columns, values))
    if existing is not None:
        if any(existing[column] != expected[column] for column in columns):
            raise ImportDataError(
                f"Existing {label} {key_values} differs from source; refusing to overwrite it."
            )
        return False
    placeholders = ", ".join("?" for _ in columns)
    connection.execute(
        f"INSERT INTO {table} ({selected_columns}) VALUES ({placeholders})",
        values,
    )
    return True


def _seed_data(connection, orders, cases, history):
    for order in orders:
        order_columns = (
            "order_number",
            "customer_name",
            "created_at",
            "delivered_at",
            "status",
            "delivery_city",
        )
        order_values = tuple(order[column] for column in order_columns)
        _insert_immutable(
            connection,
            "orders",
            order_columns,
            order_values,
            "order_number",
            order["order_number"],
            "order",
        )

        for item in order["items"]:
            item_columns = (
                "order_number",
                "line_id",
                "sku",
                "name",
                "category",
                "quantity",
                "price_rub",
            )
            item_values = (
                order["order_number"],
                item["line_id"],
                item["sku"],
                item["name"],
                item["category"],
                item["quantity"],
                item["price_rub"],
            )
            _insert_immutable(
                connection,
                "order_items",
                item_columns,
                item_values,
                ("order_number", "line_id"),
                (order["order_number"], item["line_id"]),
                f"order item {order['order_number']}/{item['line_id']}",
            )

    for case in cases:
        case_id = case["case_id"]
        existing = connection.execute(
            """
            SELECT opened_at, channel, sender_name, order_number, subject
            FROM cases
            WHERE case_id = ?
            """,
            (case_id,),
        ).fetchone()
        immutable_values = (
            case["opened_at"],
            case["channel"],
            case["sender_name"],
            case.get("order_number"),
            case["subject"],
        )
        if existing is None:
            connection.execute(
                """
                INSERT INTO cases (
                    case_id, status, opened_at, channel, sender_name,
                    order_number, subject, context_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (
                    case_id,
                    case["status"],
                    case["opened_at"],
                    case["channel"],
                    case["sender_name"],
                    case.get("order_number"),
                    case["subject"],
                ),
            )
        elif tuple(existing) != immutable_values:
            raise ImportDataError(
                f"Existing case {case_id} differs from source; refusing to overwrite it."
            )

        message = connection.execute(
            """
            SELECT author_role, body, created_at
            FROM case_messages
            WHERE case_id = ? AND source = 'INITIAL_EMAIL'
            """,
            (case_id,),
        ).fetchone()
        message_values = ("CUSTOMER", case["letter"], case["opened_at"])
        if message is None:
            connection.execute(
                """
                INSERT INTO case_messages (case_id, author_role, body, created_at, source)
                VALUES (?, 'CUSTOMER', ?, ?, 'INITIAL_EMAIL')
                """,
                (case_id, case["letter"], case["opened_at"]),
            )
        elif tuple(message) != message_values:
            raise ImportDataError(
                f"Initial email for case {case_id} differs from source; refusing to overwrite it."
            )

    for record in history:
        columns = (
            "record_id",
            "order_number",
            "item_line_id",
            "reason_code",
            "reason_detail",
            "status",
            "authorization_reference",
            "opened_at",
            "closed_at",
        )
        values = (
            record["record_id"],
            record["order_number"],
            None,
            record["reason_code"],
            record["summary"],
            record["status"],
            record["authorization_reference"],
            record["opened_at"],
            record["closed_at"],
        )
        _insert_immutable(
            connection,
            "return_history",
            columns,
            values,
            "record_id",
            record["record_id"],
            "return history record",
        )


def table_counts(connection):
    return {
        table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in TABLES
    }


def import_initial_data(database_path=DATABASE_PATH, data_directory=DATA_DIR):
    orders, cases, history = load_seed_data(data_directory)
    with closing(connect_database(database_path)) as connection:
        initialize_schema(connection)
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            _seed_data(connection, orders, cases, history)
            return table_counts(connection)


def reset_database(
    database_path=DATABASE_PATH,
    data_directory=DATA_DIR,
    *,
    confirm=False,
):
    if not confirm:
        raise ResetConfirmationRequired(
            "Database reset requires explicit confirmation (--confirm)."
        )
    orders, cases, history = load_seed_data(data_directory)
    with closing(connect_database(database_path)) as connection:
        initialize_schema(connection)
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            for table in RESET_DELETE_ORDER:
                connection.execute(f"DELETE FROM {table}")
            _seed_data(connection, orders, cases, history)
            return table_counts(connection)


def _print_counts(counts):
    print(
        "Database rows: "
        f"orders={counts['orders']}, "
        f"order_items={counts['order_items']}, "
        f"cases={counts['cases']}, "
        f"case_messages={counts['case_messages']}, "
        f"return_history={counts['return_history']}"
    )
    print(f"Database path: {DATABASE_PATH}")


def main():
    parser = argparse.ArgumentParser(description="Manage the returns SQLite database.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("import", help="Create the schema and import initial data.")
    reset_parser = commands.add_parser("reset", help="Reset the database to source data.")
    reset_parser.add_argument(
        "--confirm",
        action="store_true",
        help="Required explicit confirmation; deletes local working data.",
    )
    arguments = parser.parse_args()

    if arguments.command == "import":
        operation = import_initial_data
    else:
        if not arguments.confirm:
            parser.error("reset requires the explicit --confirm option.")
        operation = lambda: reset_database(confirm=True)

    try:
        counts = operation()
    except (ImportDataError, sqlite3.Error) as exc:
        parser.exit(1, f"Database operation failed: {exc}\n")
    action = "import completed" if arguments.command == "import" else "reset completed"
    print(action)
    _print_counts(counts)


if __name__ == "__main__":
    main()
