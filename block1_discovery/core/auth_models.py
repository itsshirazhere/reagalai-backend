"""Auth-related SQLModel tables: User, OTPCode, RefreshToken."""

from __future__ import annotations

from datetime import datetime
from typing import Optional
from uuid import uuid4

from sqlmodel import Field as SQLField, SQLModel


class User(SQLModel, table=True):
    """Application user with email/password or Google OAuth login."""

    __tablename__ = "users"

    id: str = SQLField(default_factory=lambda: str(uuid4()), primary_key=True)
    email: str = SQLField(unique=True, index=True)
    password_hash: Optional[str] = None  # None for Google-only accounts
    phone: Optional[str] = None
    phone_verified: bool = SQLField(default=False)
    google_id: Optional[str] = SQLField(default=None, index=True)
    role: str = SQLField(default="user")  # "user" | "admin"
    is_active: bool = SQLField(default=True)
    created_at: datetime = SQLField(default_factory=datetime.utcnow)
    updated_at: datetime = SQLField(default_factory=datetime.utcnow)


class OTPCode(SQLModel, table=True):
    """One-time password record for phone verification."""

    __tablename__ = "otp_codes"

    id: str = SQLField(default_factory=lambda: str(uuid4()), primary_key=True)
    user_id: str = SQLField(index=True)
    code_hash: str
    purpose: str  # "phone_verification"
    expires_at: datetime
    used_at: Optional[datetime] = None
    created_at: datetime = SQLField(default_factory=datetime.utcnow)


class RefreshToken(SQLModel, table=True):
    """Hashed refresh tokens for JWT rotation."""

    __tablename__ = "refresh_tokens"

    id: str = SQLField(default_factory=lambda: str(uuid4()), primary_key=True)
    user_id: str = SQLField(index=True)
    token_hash: str = SQLField(unique=True, index=True)
    expires_at: datetime
    revoked: bool = SQLField(default=False)
    created_at: datetime = SQLField(default_factory=datetime.utcnow)
