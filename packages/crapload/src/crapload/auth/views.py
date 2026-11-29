"""Class-based views for authentication, registration, sessions, tokens, and email flows."""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from crapload.auth.lockout import AccountLockout, default_account_lockout
from crapload.auth.models import EmailToken, PersonalAccessToken, Session
from crapload.auth.sessions import SessionManager, _resolve_default_db_or_none, serialize_user
from crapload.cbv import AllowAny, APIView, EmailStr, IsAuthenticated, Schema
from crapload.cbv.throttling import (
    LoginRateThrottle,
    PasswordResetRateThrottle,
    RegisterRateThrottle,
)
from crapload.config import Settings
from crapload.http.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
    TooManyRequestsError,
    UnauthorizedError,
    ValidationFailedError,
)
from crapload.http.response import JSONResponse, Response
from crapload.orm.fields import utc_now
from crapload.rbac.models import User
from crapload.signals import user_logged_in, user_logged_out, user_login_failed
from crapload.utils.crypto import generate_token, hash_password, sha256_hex

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.http.request import Request
    from crapload.redis import RedisClient

MIN_PASSWORD_LENGTH = 10


class LoginSchema(Schema):
    email: EmailStr
    password: str


class RegisterSchema(Schema):
    email: EmailStr
    password: str
    first_name: str = ""
    last_name: str = ""


class ProfileUpdateSchema(Schema):
    first_name: str | None = None
    last_name: str | None = None


class APITokenCreateSchema(Schema):
    name: str
    scopes: list[str] = []
    expires_at: datetime | None = None


class PasswordResetRequestSchema(Schema):
    email: EmailStr


class PasswordResetConfirmSchema(Schema):
    token: str
    new_password: str


class EmailVerifySchema(Schema):
    token: str


class MagicLinkRequestSchema(Schema):
    email: EmailStr


class MagicLinkVerifySchema(Schema):
    token: str


def _app_context(
    request: Request,
) -> tuple[Settings, DatabasePool | None, RedisClient | None]:
    app = request.app
    settings = app.settings if app is not None else Settings()
    db = _resolve_default_db_or_none(app.db if app is not None else None)
    redis = app.redis if app is not None else None
    return settings, db, redis


def _require_db(db: DatabasePool | None) -> DatabasePool:
    if db is None:
        raise ServiceUnavailableError("Database is not configured")
    return db


def _validate_password_strength(password: str, field_name: str = "password") -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValidationFailedError(
            "Validation failed",
            details={
                "fields": {
                    field_name: [f"Password must be at least {MIN_PASSWORD_LENGTH} characters long"]
                }
            },
        )


def _serialize_session(session: Session, current_session_id: str | None = None) -> dict[str, Any]:
    return {
        "id": session.pk,
        "ip_address": session.ip_address,
        "user_agent": session.user_agent,
        "created_at": session.created_at.isoformat() if session.created_at else None,
        "last_seen_at": session.last_seen_at.isoformat() if session.last_seen_at else None,
        "expires_at": session.expires_at.isoformat() if session.expires_at else None,
        "is_current": current_session_id is not None and session.pk == current_session_id,
    }


def _serialize_pat(pat: PersonalAccessToken) -> dict[str, Any]:
    return {
        "id": pat.pk,
        "name": pat.name,
        "prefix": pat.prefix,
        "scopes": list(pat.scopes or []),
        "expires_at": pat.expires_at.isoformat() if pat.expires_at else None,
        "last_used_at": pat.last_used_at.isoformat() if pat.last_used_at else None,
        "created_at": pat.created_at.isoformat() if pat.created_at else None,
    }


async def _extract_target_id(request: Request, kwargs: dict[str, Any]) -> str | None:
    target = kwargs.get("id") or request.path_params.get("id") or request.query_params.get("id")
    if target:
        return str(target)
    raw = await request.body()
    if raw.strip():
        data = await request.json()
        if isinstance(data, dict) and data.get("id"):
            return str(data["id"])
    return None


class LoginView(APIView):
    """Authenticate with email + password and issue a rotated ``HttpOnly`` session cookie."""

    permission_classes = (AllowAny,)
    throttle_classes = (LoginRateThrottle,)
    input_schema = LoginSchema
    session_manager = SessionManager()
    lockout: AccountLockout | None = None

    def _get_lockout(self, settings: Settings) -> AccountLockout:
        if self.lockout is not None:
            return self.lockout
        if (
            settings.auth_max_failed_logins == default_account_lockout.max_attempts
            and settings.auth_lockout_seconds == default_account_lockout.lockout_seconds
        ):
            return default_account_lockout
        return AccountLockout(
            max_attempts=settings.auth_max_failed_logins,
            lockout_seconds=settings.auth_lockout_seconds,
        )

    async def post(self, request: Request, **kwargs: Any) -> Response:
        settings, db, redis = _app_context(request)
        pool = _require_db(db)
        payload = LoginSchema.validate(await request.json())
        email = str(payload.email).strip().lower()
        lockout = self._get_lockout(settings)

        locked, retry_after = await lockout.is_locked(email, redis=redis)
        if locked:
            raise TooManyRequestsError(
                "Account temporarily locked due to repeated failed logins",
                code="account_locked",
                retry_after=retry_after,
            )

        user = await User.objects.filter(email__iexact=email).first(db=pool)
        if user is None or not user.check_password(payload.password):
            _attempts, now_locked = await lockout.record_failure(email, redis=redis)
            await user_login_failed.send_robust(
                LoginView,
                request=request,
                email=email,
                user=user,
                reason="account_locked" if now_locked else "invalid_credentials",
            )
            raise UnauthorizedError("Invalid email or password", code="invalid_credentials")

        await lockout.reset(email, redis=redis)

        if not user.is_active:
            await user_login_failed.send_robust(
                LoginView,
                request=request,
                email=email,
                user=user,
                reason="inactive_user",
            )
            raise ForbiddenError("Account is disabled", code="account_disabled")

        now = utc_now()
        user.last_login = now
        await User.objects.filter(id=user.pk).update(db=pool, last_login=now)

        if request.session is not None:
            await self.session_manager.revoke_session(request.session, db=pool, redis=redis)

        session, raw_token = await self.session_manager.create_session(
            user,
            request=request,
            db=pool,
            redis=redis,
            settings=settings,
        )
        request.user = user
        request.session = session

        await user_logged_in.send_robust(
            LoginView,
            request=request,
            user=user,
            session=session,
        )

        response = JSONResponse({"user": serialize_user(user)})
        self.session_manager.set_session_cookie(response, raw_token, settings=settings)
        return response


class LogoutView(APIView):
    """Revoke the active session, clear its cookie, and emit ``user_logged_out``."""

    permission_classes = (IsAuthenticated,)
    session_manager = SessionManager()

    async def post(self, request: Request, **kwargs: Any) -> Response:
        settings, db, redis = _app_context(request)
        if request.session is not None:
            await self.session_manager.revoke_session(request.session, db=db, redis=redis)
        await user_logged_out.send_robust(
            LogoutView,
            request=request,
            user=request.user,
            session=request.session,
        )
        response = JSONResponse({"ok": True})
        self.session_manager.clear_session_cookie(response, settings=settings)
        return response


class ProfileView(APIView):
    """Retrieve or update the authenticated user's profile (email is read-only)."""

    permission_classes = (IsAuthenticated,)
    input_schema = ProfileUpdateSchema
    session_manager = SessionManager()

    async def get(self, request: Request, **kwargs: Any) -> Response:
        return JSONResponse(serialize_user(request.user))

    async def patch(self, request: Request, **kwargs: Any) -> Response:
        _settings, db, redis = _app_context(request)
        pool = _require_db(db)
        data = await request.json()
        if not isinstance(data, dict):
            raise BadRequestError("Request body must be a JSON object")
        payload = ProfileUpdateSchema.validate(data, partial=True)
        updates = payload.to_dict(exclude_unset=True)

        user: User = request.user
        allowed_updates: dict[str, Any] = {}
        for field_name in ("first_name", "last_name"):
            if field_name in updates and updates[field_name] is not None:
                val = str(updates[field_name]).strip()[:50]
                setattr(user, field_name, val)
                allowed_updates[field_name] = val

        if allowed_updates and user.pk:
            await User.objects.filter(id=user.pk).update(db=pool, **allowed_updates)
            if request.session is not None and redis is not None:
                await self.session_manager._cache_session(request.session, user, redis)

        return JSONResponse(serialize_user(user))


class SessionsView(APIView):
    """List active sessions or revoke a specific session owned by the current user."""

    permission_classes = (IsAuthenticated,)
    session_manager = SessionManager()

    async def get(self, request: Request, **kwargs: Any) -> Response:
        _settings, db, _redis = _app_context(request)
        pool = _require_db(db)
        rows = (
            await Session.objects.filter(user=request.user.pk, revoked_at__isnull=True)
            .order_by("-created_at")
            .all(db=pool)
        )
        current_id = getattr(request.session, "pk", None)
        items = [_serialize_session(s, current_id) for s in rows if s.is_active()]
        return JSONResponse({"items": items})

    async def delete(self, request: Request, **kwargs: Any) -> Response:
        _settings, db, redis = _app_context(request)
        pool = _require_db(db)
        session_id = await _extract_target_id(request, kwargs)
        if not session_id:
            raise BadRequestError("Session id is required")

        target = await Session.objects.filter(
            id=session_id,
            user=request.user.pk,
            revoked_at__isnull=True,
        ).first(db=pool)
        if target is None:
            raise NotFoundError("Session not found")

        await self.session_manager.revoke_session(target, db=pool, redis=redis)
        return Response(status_code=204)


class APITokenView(APIView):
    """List, create (returning plaintext ``pat_...`` once), and revoke Personal Access Tokens."""

    permission_classes = (IsAuthenticated,)
    input_schema = APITokenCreateSchema
    session_manager = SessionManager()

    async def get(self, request: Request, **kwargs: Any) -> Response:
        _settings, db, _redis = _app_context(request)
        pool = _require_db(db)
        tokens = (
            await PersonalAccessToken.objects.filter(user=request.user.pk, revoked_at__isnull=True)
            .order_by("-created_at")
            .all(db=pool)
        )
        return JSONResponse({"items": [_serialize_pat(t) for t in tokens]})

    async def post(self, request: Request, **kwargs: Any) -> Response:
        _settings, db, _redis = _app_context(request)
        pool = _require_db(db)
        payload = APITokenCreateSchema.validate(await request.json())
        name = payload.name.strip()
        if not name:
            raise ValidationFailedError(
                "Validation failed",
                details={"fields": {"name": ["Token name cannot be blank"]}},
            )
        pat, raw_token = await self.session_manager.create_personal_access_token(
            request.user,
            name=name[:100],
            scopes=payload.scopes,
            expires_at=payload.expires_at,
            db=pool,
        )
        result = _serialize_pat(pat)
        result["token"] = raw_token
        return JSONResponse(result, status_code=201)

    async def delete(self, request: Request, **kwargs: Any) -> Response:
        _settings, db, _redis = _app_context(request)
        pool = _require_db(db)
        token_id = await _extract_target_id(request, kwargs)
        if not token_id:
            raise BadRequestError("Token id is required")

        target = await PersonalAccessToken.objects.filter(
            id=token_id,
            user=request.user.pk,
            revoked_at__isnull=True,
        ).first(db=pool)
        if target is None:
            raise NotFoundError("API token not found")

        await PersonalAccessToken.objects.filter(id=target.pk).update(db=pool, revoked_at=utc_now())
        return Response(status_code=204)


class RegisterView(APIView):
    """Self-service registration endpoint (disabled by default via ``auth_allow_registration``)."""

    permission_classes = (AllowAny,)
    throttle_classes = (RegisterRateThrottle,)
    input_schema = RegisterSchema
    session_manager = SessionManager()

    async def post(self, request: Request, **kwargs: Any) -> Response:
        settings, db, redis = _app_context(request)
        if not settings.auth_allow_registration:
            raise ForbiddenError("Registration is disabled", code="registration_disabled")

        pool = _require_db(db)
        payload = RegisterSchema.validate(await request.json())
        _validate_password_strength(payload.password, "password")
        email = str(payload.email).strip().lower()

        existing = await User.objects.filter(email__iexact=email).first(db=pool)
        if existing is not None:
            raise ConflictError("An account with this email already exists", code="email_exists")

        user = User(
            email=email,
            first_name=payload.first_name.strip()[:50],
            last_name=payload.last_name.strip()[:50],
            is_active=True,
        )
        user.set_password(payload.password)
        await user.save(db=pool)

        session, raw_token = await self.session_manager.create_session(
            user,
            request=request,
            db=pool,
            redis=redis,
            settings=settings,
        )
        request.user = user
        request.session = session

        await user_logged_in.send_robust(
            RegisterView,
            request=request,
            user=user,
            session=session,
        )

        response = JSONResponse({"user": serialize_user(user)}, status_code=201)
        self.session_manager.set_session_cookie(response, raw_token, settings=settings)
        return response


class PasswordResetRequestView(APIView):
    """Enumeration-safe password reset request (disabled unless ``auth_allow_password_reset``)."""

    permission_classes = (AllowAny,)
    throttle_classes = (PasswordResetRateThrottle,)
    input_schema = PasswordResetRequestSchema

    async def dispatch_reset_token(
        self, request: Request, user: User, raw_token: str
    ) -> None:  # pragma: no cover - hook for mailers/tests
        """Hook for delivering the password reset token (override or connect email service)."""

    async def post(self, request: Request, **kwargs: Any) -> Response:
        settings, db, _redis = _app_context(request)
        if not settings.auth_allow_password_reset:
            raise ForbiddenError("Password reset is disabled", code="password_reset_disabled")

        pool = _require_db(db)
        payload = PasswordResetRequestSchema.validate(await request.json())
        email = str(payload.email).strip().lower()

        user = await User.objects.filter(email__iexact=email).first(db=pool)
        if user is not None and user.is_active:
            raw_token = generate_token(32)
            await EmailToken.objects.create(
                db=pool,
                user=user,
                purpose="password_reset",
                token_hash=sha256_hex(raw_token),
                expires_at=utc_now() + timedelta(hours=1),
            )
            await self.dispatch_reset_token(request, user, raw_token)

        return JSONResponse(
            {
                "ok": True,
                "message": "If an account exists, password reset instructions have been sent.",
            }
        )


class PasswordResetConfirmView(APIView):
    """Single-use token password reset confirmation (disabled unless ``auth_allow_password_reset``)."""

    permission_classes = (AllowAny,)
    throttle_classes = (PasswordResetRateThrottle,)
    input_schema = PasswordResetConfirmSchema
    session_manager = SessionManager()

    async def post(self, request: Request, **kwargs: Any) -> Response:
        settings, db, redis = _app_context(request)
        if not settings.auth_allow_password_reset:
            raise ForbiddenError("Password reset is disabled", code="password_reset_disabled")

        pool = _require_db(db)
        payload = PasswordResetConfirmSchema.validate(await request.json())
        _validate_password_strength(payload.new_password, "new_password")
        token_hash = sha256_hex(payload.token.strip())

        email_token = await EmailToken.objects.filter(
            token_hash=token_hash,
            purpose="password_reset",
            used_at__isnull=True,
        ).first(db=pool)
        if email_token is None or not email_token.is_valid():
            raise BadRequestError("Invalid or expired password reset token", code="invalid_token")

        now = utc_now()
        updated = await EmailToken.objects.filter(
            id=email_token.pk,
            used_at__isnull=True,
        ).update(db=pool, used_at=now)
        if updated == 0:
            raise BadRequestError("Password reset token already used", code="invalid_token")

        new_hash = hash_password(payload.new_password)
        await User.objects.filter(id=email_token.user_id).update(db=pool, password_hash=new_hash)
        with contextlib.suppress(Exception):
            await self.session_manager.revoke_all_user_sessions(
                email_token.user_id,
                db=pool,
                redis=redis,
            )

        return JSONResponse({"ok": True})


class EmailVerifyView(APIView):
    """Verify a user's email address using a single-use ``verify_email`` token."""

    permission_classes = (AllowAny,)
    input_schema = EmailVerifySchema

    async def post(self, request: Request, **kwargs: Any) -> Response:
        _settings, db, _redis = _app_context(request)
        pool = _require_db(db)
        payload = EmailVerifySchema.validate(await request.json())
        token_hash = sha256_hex(payload.token.strip())

        email_token = await EmailToken.objects.filter(
            token_hash=token_hash,
            purpose="verify_email",
            used_at__isnull=True,
        ).first(db=pool)
        if email_token is None or not email_token.is_valid():
            raise BadRequestError("Invalid or expired verification token", code="invalid_token")

        now = utc_now()
        updated = await EmailToken.objects.filter(
            id=email_token.pk,
            used_at__isnull=True,
        ).update(db=pool, used_at=now)
        if updated == 0:
            raise BadRequestError("Verification token already used", code="invalid_token")

        await User.objects.filter(id=email_token.user_id).update(db=pool, email_verified_at=now)
        return JSONResponse({"ok": True})


class MagicLinkRequestView(APIView):
    """Request a single-use magic sign-in link (guarded by ``auth_allow_magic_links``)."""

    permission_classes = (AllowAny,)
    throttle_classes = (LoginRateThrottle,)
    input_schema = MagicLinkRequestSchema

    async def dispatch_magic_link(
        self, request: Request, user: User, raw_token: str
    ) -> None:  # pragma: no cover - hook for mailers/tests
        """Hook for delivering the magic link token."""

    async def post(self, request: Request, **kwargs: Any) -> Response:
        settings, db, _redis = _app_context(request)
        if not settings.auth_allow_magic_links:
            raise ForbiddenError(
                "Magic link authentication is disabled", code="magic_link_disabled"
            )

        pool = _require_db(db)
        payload = MagicLinkRequestSchema.validate(await request.json())
        email = str(payload.email).strip().lower()

        user = await User.objects.filter(email__iexact=email).first(db=pool)
        if user is not None and user.is_active:
            raw_token = generate_token(32)
            await EmailToken.objects.create(
                db=pool,
                user=user,
                purpose="magic_link",
                token_hash=sha256_hex(raw_token),
                expires_at=utc_now() + timedelta(minutes=15),
            )
            await self.dispatch_magic_link(request, user, raw_token)

        return JSONResponse(
            {
                "ok": True,
                "message": "If an account exists, a sign-in link has been sent.",
            }
        )


class MagicLinkVerifyView(APIView):
    """Verify a single-use ``magic_link`` token and issue a rotated session cookie."""

    permission_classes = (AllowAny,)
    throttle_classes = (LoginRateThrottle,)
    input_schema = MagicLinkVerifySchema
    session_manager = SessionManager()

    async def post(self, request: Request, **kwargs: Any) -> Response:
        settings, db, redis = _app_context(request)
        if not settings.auth_allow_magic_links:
            raise ForbiddenError(
                "Magic link authentication is disabled", code="magic_link_disabled"
            )

        pool = _require_db(db)
        payload = MagicLinkVerifySchema.validate(await request.json())
        token_hash = sha256_hex(payload.token.strip())

        email_token = (
            await EmailToken.objects.filter(
                token_hash=token_hash,
                purpose="magic_link",
                used_at__isnull=True,
            )
            .select_related("user")
            .first(db=pool)
        )
        if email_token is None or not email_token.is_valid():
            raise BadRequestError("Invalid or expired magic link token", code="invalid_token")

        user = email_token.user
        if user is None and email_token.user_id:
            user = await User.objects.filter(id=email_token.user_id).first(db=pool)
        if user is None or not user.is_active:
            raise ForbiddenError("Account is disabled", code="account_disabled")

        now = utc_now()
        updated = await EmailToken.objects.filter(
            id=email_token.pk,
            used_at__isnull=True,
        ).update(db=pool, used_at=now)
        if updated == 0:
            raise BadRequestError("Magic link token already used", code="invalid_token")

        user.last_login = now
        user_updates: dict[str, Any] = {"last_login": now}
        if user.email_verified_at is None:
            user.email_verified_at = now
            user_updates["email_verified_at"] = now
        await User.objects.filter(id=user.pk).update(db=pool, **user_updates)

        if request.session is not None:
            await self.session_manager.revoke_session(request.session, db=pool, redis=redis)

        session, raw_token = await self.session_manager.create_session(
            user,
            request=request,
            db=pool,
            redis=redis,
            settings=settings,
        )
        request.user = user
        request.session = session

        await user_logged_in.send_robust(
            MagicLinkVerifyView,
            request=request,
            user=user,
            session=session,
        )

        response = JSONResponse({"user": serialize_user(user)})
        self.session_manager.set_session_cookie(response, raw_token, settings=settings)
        return response


__all__ = [
    "APITokenCreateSchema",
    "APITokenView",
    "EmailVerifySchema",
    "EmailVerifyView",
    "LoginSchema",
    "LoginView",
    "LogoutView",
    "MagicLinkRequestSchema",
    "MagicLinkRequestView",
    "MagicLinkVerifySchema",
    "MagicLinkVerifyView",
    "PasswordResetConfirmSchema",
    "PasswordResetConfirmView",
    "PasswordResetRequestSchema",
    "PasswordResetRequestView",
    "ProfileUpdateSchema",
    "ProfileView",
    "RegisterSchema",
    "RegisterView",
    "SessionsView",
]
