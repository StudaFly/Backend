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

    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""
    AWS_REGION: str = "eu-west-3"
    S3_BUCKET_NAME: str = "studafly-documents"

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
