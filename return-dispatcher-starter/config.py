import os
import secrets

from dotenv import load_dotenv

load_dotenv()


class Config:
    SECRET_KEY = os.getenv("FLASK_SECRET_KEY") or secrets.token_hex(32)
    DEBUG = os.getenv("FLASK_DEBUG", "0").strip().lower() in {"1", "true", "yes"}
    HOST = os.getenv("FLASK_HOST", "127.0.0.1")
    PORT = int(os.getenv("FLASK_PORT", "5000"))
    CUSTOMER_DEMO_CASE_ID = os.getenv("CUSTOMER_DEMO_CASE_ID") or None
    YANDEX_API_KEY = os.getenv("YANDEX_API_KEY") or None
    YANDEX_FOLDER_ID = os.getenv("YANDEX_FOLDER_ID") or None
    YANDEX_MODEL_URI = os.getenv("YANDEX_MODEL_URI") or None
    YANDEX_BASE_URL = os.getenv(
        "YANDEX_BASE_URL",
        "https://ai.api.cloud.yandex.net/v1",
    )
    YANDEX_TEMPERATURE = float(os.getenv("YANDEX_TEMPERATURE", "0.1"))
    YANDEX_MAX_TOKENS = int(os.getenv("YANDEX_MAX_TOKENS", "6000"))
    YANDEX_TIMEOUT_SECONDS = float(os.getenv("YANDEX_TIMEOUT_SECONDS", "60"))
