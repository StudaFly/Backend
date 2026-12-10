import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import EmailStr, Field, field_validator, model_validator

from src.app.core.locale import Locale
from src.app.models.enums import AccountType, OrgRole
from src.app.schemas.common import StudaFlyBaseModel
from src.app.schemas.organization import OrganizationSummary


class UserCreate(StudaFlyBaseModel):
    email: EmailStr
    password: str
    name: str

    @field_validator("password")
    @classmethod
    def password_min_length(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("Password must be at least 8 characters")
        return v


class UserLogin(StudaFlyBaseModel):
    email: EmailStr
    password: str


class PremiumRead(StudaFlyBaseModel):
    active: bool
    source: Literal["purchase", "admin_grant", "organization", "grandfathered"] | None = None
    until: date | None = None


class UserRead(StudaFlyBaseModel):
    id: uuid.UUID
    email: str
    name: str
    account_type: AccountType
    org_role: OrgRole | None = None
    organization: OrganizationSummary | None = None
    role: str = Field(description="Deprecated: use accountType and orgRole.")
    institution_id: uuid.UUID | None = Field(
        default=None, description="Deprecated: use organization.id."
    )
    premium: PremiumRead
    is_premium: bool = Field(description="Deprecated: use premium.active.")
    mfa_enabled: bool = False
    email_verified: bool
    oauth_provider: str | None
    avatar_emoji: str | None
    phone: str | None
    enable_notifications: bool
    locale: Locale | None = None
    created_at: datetime


class UserUpdate(StudaFlyBaseModel):
    first_name: str | None = None
    last_name: str | None = None
    phone: str | None = None
    institution: str | None = None
    enable_notifications: bool | None = None
    avatar_emoji: str | None = None
    profile_picture_uri: str | None = None
    locale: Locale | None = None


class AuthResponse(StudaFlyBaseModel):
    user: UserRead
    access_token: str
    refresh_token: str
    mfa_required: bool = False
    # True when the account was just created (OAuth sign-up): clients run the onboarding.
    is_new_user: bool = False


class GoogleAuthRequest(StudaFlyBaseModel):
    """Either an ID token (mobile, native sign-in) or an authorization code (web popup)."""

    id_token: str | None = None
    code: str | None = None

    @model_validator(mode="after")
    def exactly_one_credential(self) -> "GoogleAuthRequest":
        if bool(self.id_token) == bool(self.code):
            raise ValueError("Provide either idToken or code")
        return self


class MicrosoftAuthRequest(StudaFlyBaseModel):
    """ID token obtained by the client from Microsoft (MSAL, web or mobile)."""

    id_token: str = Field(min_length=1)


class AppleAuthRequest(StudaFlyBaseModel):
    """What Sign in with Apple returns to the client (iOS native sheet or web popup)."""

    id_token: str = Field(min_length=1)
    authorization_code: str = Field(min_length=1)
    # Raw nonce: Apple received its SHA-256 and put it in the identity token.
    nonce: str = Field(min_length=16, max_length=128)
    # Apple shares the name with the client on the very first authorization only.
    first_name: str | None = Field(default=None, max_length=100)
    last_name: str | None = Field(default=None, max_length=100)


class RefreshRequest(StudaFlyBaseModel):
    refresh_token: str


class VerifyEmailRequest(StudaFlyBaseModel):
    token: str


class ForgotPasswordRequest(StudaFlyBaseModel):
    email: EmailStr


class ResetPasswordRequest(StudaFlyBaseModel):
    token: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def password_min_length(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("Password must be at least 8 characters")
        return v


class MfaCodeRequest(StudaFlyBaseModel):
    code: str


class MfaSetupRead(StudaFlyBaseModel):
    secret: str
    otpauth_uri: str


class MfaActivationResponse(AuthResponse):
    backup_codes: list[str]
