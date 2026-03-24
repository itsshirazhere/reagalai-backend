"""Auth endpoints: register, login, Google OAuth, phone OTP, token refresh, logout."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Union

from fastapi import APIRouter, Depends, HTTPException, status
from sqlmodel.ext.asyncio.session import AsyncSession

from api.dependencies import get_db
from api.auth.dependencies import get_current_user
from api.auth.schemas import (
    GoogleLoginRequest,
    LoginRequest,
    NeedsPhoneResponse,
    OTPSentResponse,
    RefreshRequest,
    RefreshResponse,
    RegisterRequest,
    SendOTPRequest,
    TokenResponse,
    UserOut,
    VerifyPhoneRequest,
)
from api.auth.service import (
    create_otp,
    create_refresh_token,
    create_user,
    get_user_by_email,
    get_user_by_google_id,
    get_user_by_id,
    revoke_all_refresh_tokens,
    send_otp_sms,
    validate_and_rotate_refresh_token,
    verify_google_id_token,
    verify_otp_code,
)
from api.auth.utils import (
    create_access_token,
    hash_password,
    resolve_role,
    verify_password,
)
from core.auth_models import User

router = APIRouter(prefix="/auth", tags=["auth"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _token_response(user: User, access_token: str, refresh_token: str) -> TokenResponse:
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        user=UserOut(
            id=user.id,
            email=user.email,
            phone=user.phone,
            phone_verified=user.phone_verified,
            role=user.role,
            is_active=user.is_active,
        ),
    )


# ---------------------------------------------------------------------------
# Email/password registration
# ---------------------------------------------------------------------------


@router.post("/register", response_model=OTPSentResponse, status_code=201)
async def register(
    body: RegisterRequest,
    db: AsyncSession = Depends(get_db),
) -> OTPSentResponse:
    """Register with email + password + phone. Sends OTP to phone for verification."""
    if await get_user_by_email(db, body.email):
        raise HTTPException(status_code=400, detail="Email already registered")

    role = resolve_role(body.email)
    user = await create_user(db, body.email, hash_password(body.password), body.phone, None, role)

    code = await create_otp(db, user.id, "phone_verification")
    send_otp_sms(body.phone, code)

    return OTPSentResponse(user_id=user.id, message=f"OTP sent to {body.phone}")


# ---------------------------------------------------------------------------
# Email/password login
# ---------------------------------------------------------------------------


@router.post("/login")
async def login(
    body: LoginRequest,
    db: AsyncSession = Depends(get_db),
) -> Union[TokenResponse, OTPSentResponse]:
    """Login with email + password. Returns tokens or requires phone verification."""
    user = await get_user_by_email(db, body.email)
    if not user or not user.password_hash or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account disabled")

    if not user.phone_verified:
        # Resend OTP so they can verify
        code = await create_otp(db, user.id, "phone_verification")
        if user.phone:
            send_otp_sms(user.phone, code)
        return OTPSentResponse(
            user_id=user.id,
            message="Phone verification required. OTP sent.",
        )

    access_token = create_access_token(user.id, user.role)
    refresh_token = await create_refresh_token(db, user.id)
    return _token_response(user, access_token, refresh_token)


# ---------------------------------------------------------------------------
# Google OAuth
# ---------------------------------------------------------------------------


@router.post("/google")
async def google_auth(
    body: GoogleLoginRequest,
    db: AsyncSession = Depends(get_db),
) -> Union[TokenResponse, OTPSentResponse, NeedsPhoneResponse]:
    """Login or register via Google ID token. May require phone verification."""
    try:
        google_data = await verify_google_id_token(body.id_token)
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))

    google_id: str = google_data["sub"]
    email: str = google_data.get("email", "")

    # Look up by google_id first, then email (to link existing accounts)
    user = await get_user_by_google_id(db, google_id)
    if not user and email:
        user = await get_user_by_email(db, email)
        if user:
            # Link Google to existing account
            user.google_id = google_id
            user.updated_at = datetime.now(timezone.utc)
            db.add(user)
            await db.commit()
            await db.refresh(user)

    if not user:
        # Brand-new user — need a phone number
        phone = body.phone
        if not phone:
            # Create a stub account and ask for phone
            role = resolve_role(email)
            user = await create_user(db, email, None, None, google_id, role)
            return NeedsPhoneResponse(
                user_id=user.id,
                message="Account created. Please provide your phone number for verification.",
            )
        role = resolve_role(email)
        user = await create_user(db, email, None, phone, google_id, role)
    else:
        # Existing user — update phone if provided and not set yet
        if body.phone and not user.phone:
            user.phone = body.phone
            user.updated_at = datetime.now(timezone.utc)
            db.add(user)
            await db.commit()
            await db.refresh(user)

    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account disabled")

    if not user.phone_verified:
        phone = user.phone
        if not phone:
            return NeedsPhoneResponse(
                user_id=user.id,
                message="Please provide your phone number for verification.",
            )
        code = await create_otp(db, user.id, "phone_verification")
        send_otp_sms(phone, code)
        return OTPSentResponse(user_id=user.id, message=f"OTP sent to {phone}")

    access_token = create_access_token(user.id, user.role)
    refresh_token = await create_refresh_token(db, user.id)
    return _token_response(user, access_token, refresh_token)


# ---------------------------------------------------------------------------
# Phone verification
# ---------------------------------------------------------------------------


@router.post("/verify-phone", response_model=TokenResponse)
async def verify_phone(
    body: VerifyPhoneRequest,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """Verify OTP code sent to phone. Returns tokens on success."""
    user = await get_user_by_id(db, body.user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if not await verify_otp_code(db, user.id, body.code, "phone_verification"):
        raise HTTPException(status_code=400, detail="Invalid or expired OTP")

    user.phone_verified = True
    user.updated_at = datetime.now(timezone.utc)
    db.add(user)
    await db.commit()
    await db.refresh(user)

    access_token = create_access_token(user.id, user.role)
    refresh_token = await create_refresh_token(db, user.id)
    return _token_response(user, access_token, refresh_token)


@router.post("/send-otp", response_model=OTPSentResponse)
async def send_otp(
    body: SendOTPRequest,
    db: AsyncSession = Depends(get_db),
) -> OTPSentResponse:
    """Resend OTP to the user's phone number."""
    user = await get_user_by_id(db, body.user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if not user.phone:
        raise HTTPException(status_code=400, detail="No phone number on account")

    code = await create_otp(db, user.id, "phone_verification")
    send_otp_sms(user.phone, code)
    return OTPSentResponse(user_id=user.id, message=f"OTP sent to {user.phone}")


# ---------------------------------------------------------------------------
# Token refresh + logout
# ---------------------------------------------------------------------------


@router.post("/refresh", response_model=RefreshResponse)
async def refresh_token(
    body: RefreshRequest,
    db: AsyncSession = Depends(get_db),
) -> RefreshResponse:
    """Exchange a refresh token for a new access + refresh token pair (rotation)."""
    user = await validate_and_rotate_refresh_token(db, body.refresh_token)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired refresh token")
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account disabled")

    new_access = create_access_token(user.id, user.role)
    new_refresh = await create_refresh_token(db, user.id)
    return RefreshResponse(access_token=new_access, refresh_token=new_refresh)


@router.post("/logout")
async def logout(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Revoke all refresh tokens for the current user."""
    await revoke_all_refresh_tokens(db, current_user.id)
    return {"message": "Logged out successfully"}


# ---------------------------------------------------------------------------
# Current user
# ---------------------------------------------------------------------------


@router.get("/me", response_model=UserOut)
async def me(current_user: User = Depends(get_current_user)) -> UserOut:
    """Return the authenticated user's profile."""
    return UserOut(
        id=current_user.id,
        email=current_user.email,
        phone=current_user.phone,
        phone_verified=current_user.phone_verified,
        role=current_user.role,
        is_active=current_user.is_active,
    )
