"""Auth business logic: user CRUD, OTP, refresh tokens, Google OAuth."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import structlog
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from core.auth_models import OTPCode, RefreshToken, User
from api.auth.utils import (
    create_raw_refresh_token,
    generate_otp,
    get_refresh_token_expiry,
    hash_otp,
    hash_token,
    verify_otp,
)

log = structlog.get_logger(__name__)

_GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/tokeninfo"
_GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")

_TWILIO_SID = os.getenv("TWILIO_ACCOUNT_SID", "")
_TWILIO_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "")
_TWILIO_FROM = os.getenv("TWILIO_FROM_NUMBER", "")

_OTP_EXPIRE_MINUTES = 10


# ---------------------------------------------------------------------------
# User queries
# ---------------------------------------------------------------------------


async def get_user_by_email(db: AsyncSession, email: str) -> User | None:
    result = await db.exec(  # type: ignore[call-overload]
        select(User).where(User.email == email.strip().lower())
    )
    return result.first()


async def get_user_by_id(db: AsyncSession, user_id: str) -> User | None:
    return await db.get(User, user_id)


async def get_user_by_google_id(db: AsyncSession, google_id: str) -> User | None:
    result = await db.exec(  # type: ignore[call-overload]
        select(User).where(User.google_id == google_id)
    )
    return result.first()


async def create_user(
    db: AsyncSession,
    email: str,
    password_hash: str | None,
    phone: str | None,
    google_id: str | None,
    role: str,
) -> User:
    user = User(
        email=email.strip().lower(),
        password_hash=password_hash,
        phone=phone,
        google_id=google_id,
        role=role,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


# ---------------------------------------------------------------------------
# Google OAuth
# ---------------------------------------------------------------------------


async def verify_google_id_token(id_token: str) -> dict[str, Any]:
    """Verify Google ID token via Google's tokeninfo endpoint."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(_GOOGLE_TOKEN_URL, params={"id_token": id_token})
    if resp.status_code != 200:
        raise ValueError(f"Google tokeninfo rejected token: {resp.text}")
    data: dict[str, Any] = resp.json()
    if "error" in data:
        raise ValueError(f"Google token error: {data['error']}")
    if _GOOGLE_CLIENT_ID and data.get("aud") != _GOOGLE_CLIENT_ID:
        raise ValueError("Token audience mismatch — wrong Google client ID")
    return data  # contains: sub, email, name, picture, email_verified


# ---------------------------------------------------------------------------
# OTP
# ---------------------------------------------------------------------------


async def create_otp(db: AsyncSession, user_id: str, purpose: str) -> str:
    """Generate, store (hashed), and return plaintext OTP. Invalidates prior codes."""
    # Invalidate existing unexpired OTPs for this user+purpose
    existing = await db.exec(  # type: ignore[call-overload]
        select(OTPCode).where(
            OTPCode.user_id == user_id,
            OTPCode.purpose == purpose,
            OTPCode.used_at == None,  # noqa: E711
        )
    )
    for old in existing.all():
        old.used_at = datetime.now(timezone.utc)
        db.add(old)

    code = generate_otp()
    otp = OTPCode(
        user_id=user_id,
        code_hash=hash_otp(code),
        purpose=purpose,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=_OTP_EXPIRE_MINUTES),
    )
    db.add(otp)
    await db.commit()
    return code


async def verify_otp_code(db: AsyncSession, user_id: str, code: str, purpose: str) -> bool:
    """Verify OTP. Marks as used on success. Returns True if valid."""
    result = await db.exec(  # type: ignore[call-overload]
        select(OTPCode)
        .where(
            OTPCode.user_id == user_id,
            OTPCode.purpose == purpose,
            OTPCode.used_at == None,  # noqa: E711
        )
        .order_by(OTPCode.created_at.desc())  # type: ignore[union-attr]
    )
    otp = result.first()
    if not otp:
        return False

    # Compare expiry (make naive datetime timezone-aware for comparison)
    expires = otp.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires < datetime.now(timezone.utc):
        return False

    if not verify_otp(code, otp.code_hash):
        return False

    otp.used_at = datetime.now(timezone.utc)
    db.add(otp)
    await db.commit()
    return True


def send_otp_sms(phone: str, code: str) -> None:
    """Send OTP via Twilio. Falls back to logging if Twilio is not configured."""
    if not (_TWILIO_SID and _TWILIO_TOKEN and _TWILIO_FROM):
        log.warning("otp_sms_skipped", phone=phone, code=code, reason="Twilio not configured")
        return
    try:
        from twilio.rest import Client  # type: ignore[import-untyped]

        client = Client(_TWILIO_SID, _TWILIO_TOKEN)
        client.messages.create(
            body=f"Your Reagal AI verification code is: {code}. Valid for {_OTP_EXPIRE_MINUTES} minutes.",
            from_=_TWILIO_FROM,
            to=phone,
        )
        log.info("otp_sent", phone=phone)
    except Exception as exc:
        log.error("otp_send_failed", phone=phone, error=str(exc))


# ---------------------------------------------------------------------------
# Refresh tokens
# ---------------------------------------------------------------------------


async def create_refresh_token(db: AsyncSession, user_id: str) -> str:
    """Create and store a hashed refresh token. Returns the plaintext token."""
    raw = create_raw_refresh_token()
    token = RefreshToken(
        user_id=user_id,
        token_hash=hash_token(raw),
        expires_at=get_refresh_token_expiry(),
    )
    db.add(token)
    await db.commit()
    return raw


async def validate_and_rotate_refresh_token(db: AsyncSession, raw_token: str) -> User | None:
    """Validate refresh token, revoke it (rotation), return User. Returns None if invalid."""
    token_hash = hash_token(raw_token)
    result = await db.exec(  # type: ignore[call-overload]
        select(RefreshToken).where(
            RefreshToken.token_hash == token_hash,
            RefreshToken.revoked == False,  # noqa: E712
        )
    )
    token = result.first()
    if not token:
        return None

    expires = token.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires < datetime.now(timezone.utc):
        return None

    # Revoke the used token (rotation — caller issues a new one)
    token.revoked = True
    db.add(token)
    await db.commit()

    return await get_user_by_id(db, token.user_id)


async def revoke_all_refresh_tokens(db: AsyncSession, user_id: str) -> None:
    """Revoke all active refresh tokens for a user (logout)."""
    result = await db.exec(  # type: ignore[call-overload]
        select(RefreshToken).where(
            RefreshToken.user_id == user_id,
            RefreshToken.revoked == False,  # noqa: E712
        )
    )
    for token in result.all():
        token.revoked = True
        db.add(token)
    await db.commit()
