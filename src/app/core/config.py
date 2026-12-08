from pydantic_settings import BaseSettings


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

    ANTHROPIC_API_KEY: str = ""
    ANTHROPIC_MODEL: str = "claude-sonnet-5-5"
    AI_CACHE_TTL: int = 86400
    AI_TASK_GENERATION_ENABLED: bool = False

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


settings = Settings()
