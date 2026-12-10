import json
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings

ResponseFormat = Literal["json_schema", "json_object", "none"]


def parse_provider_chain(value: str) -> list[str]:
    names: list[str] = []
    for part in value.split(","):
        name = part.strip().lower()
        if name and name not in names:
            names.append(name)
    return names


def parse_extra_body(field: str, value: str) -> dict:
    try:
        body = json.loads(value or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"{field} must be a JSON object, got invalid JSON: {exc.msg}") from None
    if not isinstance(body, dict):
        raise ValueError(f"{field} must be a JSON object, got {type(body).__name__}")
    return body


class Settings(BaseSettings):
    APP_ENV: str = "development"
    SECRET_KEY: str = "changeme-in-production-must-be-at-least-32-chars!!"
    MFA_ENCRYPTION_KEY: str = ""
    ACCOUNT_DELETION_DELAY_DAYS: int = 30
    AUDIT_RETENTION_DAYS: int = 365
    API_V1_PREFIX: str = "/api/v1"
    CORS_ORIGINS: list[str] = [
        "http://localhost:5173",
        "http://localhost:8081",
        "http://localhost:19006",
    ]

    DATABASE_URL: str = "postgresql+asyncpg://user:password@localhost:5432/studafly"
    REDIS_URL: str = "redis://localhost:6379/0"

    AI_ENABLED: bool = False
    AI_PROVIDER_CHAIN: str = "groq"
    AI_SYNC_BUDGET_S: float = 8
    AI_USER_DAILY_LIMIT: int = 10
    AI_GLOBAL_DAILY_LIMIT: int = 300

    AI_OLLAMA_BASE_URL: str = "http://localhost:11434/v1"
    AI_OLLAMA_MODEL: str = "qwen3.6:35b"
    AI_OLLAMA_TIMEOUT_S: float = 300
    AI_OLLAMA_RESPONSE_FORMAT: ResponseFormat = "json_schema"
    AI_OLLAMA_EXTRA_BODY: str = '{"max_tokens": 32768}'
    AI_OLLAMA_BACKGROUND_ONLY: bool = True

    AI_GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"
    AI_GROQ_API_KEY: str = ""
    AI_GROQ_MODEL: str = "openai/gpt-oss-120b"
    AI_GROQ_TIMEOUT_S: float = 60
    AI_GROQ_RESPONSE_FORMAT: ResponseFormat = "json_schema"
    AI_GROQ_EXTRA_BODY: str = "{}"
    AI_GROQ_BACKGROUND_ONLY: bool = False

    # Object storage of the documents: any S3-compatible service (Cloudflare R2 in production,
    # MinIO in development). Changing provider only changes these variables.
    STORAGE_ENDPOINT_URL: str = ""
    STORAGE_BUCKET: str = "studafly-documents"
    STORAGE_ACCESS_KEY_ID: str = ""
    STORAGE_SECRET_ACCESS_KEY: str = ""
    STORAGE_REGION: str = "auto"

    # Key encryption key (base64, 32 bytes) wrapping each user's document key. Required in
    # every environment: losing it makes every stored document unreadable.
    # Generate one with `make documents-key`.
    DOCUMENTS_MASTER_KEY: str = ""
    DOCUMENTS_MAX_FILE_SIZE_MB: int = 15
    DOCUMENTS_USER_QUOTA_MB: int = 250
    DOCUMENTS_UPLOADS_PER_HOUR: int = 30
    DOCUMENTS_EXPIRING_SOON_DAYS: int = 30
    # Expiry reminders, in days before the expiry date (plus one once it has expired).
    DOCUMENTS_REMINDER_DAYS: list[int] = [90, 30, 7]
    DOCUMENTS_EXPORTS_PER_HOUR: int = 5
    DOCUMENTS_ACCESS_LOG_RETENTION_DAYS: int = 365

    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    # Microsoft sign-in: Application (client) ID of the Entra ID app registration
    # (supported accounts: any Entra ID tenant + personal accounts, i.e. tenant "common").
    MICROSOFT_CLIENT_ID: str = ""
    MICROSOFT_CLIENT_SECRET: str = ""
    # Sign in with Apple. Native iOS tokens are issued for the app bundle ID, web ones for
    # the Services ID. The "Sign in with Apple" key (.p8) signs the client secret used to
    # exchange authorization codes and revoke tokens (account deletion).
    APPLE_CLIENT_ID: str = ""  # App bundle ID, e.g. com.studafly.mobile
    APPLE_WEB_CLIENT_ID: str = ""  # Services ID, e.g. com.studafly.web
    APPLE_WEB_REDIRECT_URI: str = ""  # Return URL registered on the Services ID
    APPLE_TEAM_ID: str = ""
    APPLE_KEY_ID: str = ""
    APPLE_PRIVATE_KEY: str = ""  # Content of the .p8 file ("\n" escapes accepted)

    STRIPE_SECRET_KEY: str = ""
    STRIPE_WEBHOOK_SECRET: str = ""

    PUSH_NOTIFICATIONS_ENABLED: bool = True
    EXPO_PUSH_URL: str = "https://exp.host/--/api/v2/push/send"
    # Optional: only needed if "enhanced push security" is turned on in the Expo project.
    EXPO_ACCESS_TOKEN: str = ""

    FCM_SERVER_KEY: str = ""
    APNS_KEY_ID: str = ""
    APNS_TEAM_ID: str = ""
    APNS_PRIVATE_KEY: str = ""

    SES_FROM_EMAIL: str = "noreply@studafly.com"

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}

    @model_validator(mode="after")
    def _check_ai_extra_bodies(self) -> "Settings":
        for field in type(self).model_fields:
            if field.startswith("AI_") and field.endswith("_EXTRA_BODY"):
                parse_extra_body(field, getattr(self, field))
        return self


settings = Settings()
