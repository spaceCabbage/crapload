"""OAuth2 PKCE flow and Google / GitHub provider integrations powered by ``httpx``."""

from __future__ import annotations

import base64
import hashlib
import json
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx

from crapload.auth.models import OAuthAccount
from crapload.auth.sessions import SessionManager, _resolve_default_db_or_none, serialize_user
from crapload.cbv import AllowAny, APIView
from crapload.config import Settings
from crapload.http.client import get_shared_http_client
from crapload.http.exceptions import (
    BadRequestError,
    ForbiddenError,
    ServiceUnavailableError,
)
from crapload.http.response import JSONResponse, RedirectResponse, Response
from crapload.orm.fields import utc_now
from crapload.rbac.models import User
from crapload.signals import user_logged_in
from crapload.utils.crypto import SignatureError, generate_token, sign_value, unsign_value

if TYPE_CHECKING:
    from crapload.http.request import Request


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def generate_pkce_pair() -> tuple[str, str]:
    """Generate an RFC 7636 PKCE ``(code_verifier, code_challenge)`` pair using S256."""
    verifier = _b64url(generate_token(32).encode("ascii"))[:64]
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def sign_oauth_state(payload: dict[str, Any], secret: str) -> str:
    """Sign an OAuth state payload with HMAC-SHA256 and embedded timestamp."""
    serialized = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    return sign_value(serialized, secret, salt="oauth_state")


def unsign_oauth_state(state: str, secret: str, *, max_age: int = 600) -> dict[str, Any]:
    """Verify and decode a signed OAuth ``state`` token."""
    try:
        raw = unsign_value(state, secret, salt="oauth_state", max_age=max_age)
        parsed = json.loads(raw)
    except (SignatureError, ValueError) as exc:
        raise BadRequestError("Invalid or expired OAuth state", code="invalid_oauth_state") from exc
    if not isinstance(parsed, dict):
        raise BadRequestError("Malformed OAuth state payload", code="invalid_oauth_state")
    return parsed


@dataclass(slots=True, frozen=True)
class OAuthUserProfile:
    """Normalized user profile returned by an OAuth provider."""

    provider: str
    provider_user_id: str
    email: str
    email_verified: bool
    first_name: str
    last_name: str
    raw_profile: dict[str, Any]


async def _http_request_json(
    url: str,
    *,
    method: str = "GET",
    data: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
    client: httpx.AsyncClient | None = None,
) -> Any:
    encoded = urllib.parse.urlencode(data).encode("utf-8") if data is not None else None
    req_headers = {"Accept": "application/json", "User-Agent": "crapload-oauth/1.0"}
    if headers:
        req_headers.update(headers)
    if encoded is not None:
        req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    active_client = client or get_shared_http_client()
    try:
        resp = await active_client.request(
            method,
            url,
            content=encoded,
            headers=req_headers,
            timeout=timeout,
        )
        if resp.status_code >= 400:
            raise BadRequestError(
                f"OAuth provider HTTP error {resp.status_code}", code="oauth_provider_error"
            )
        return resp.json()
    except BadRequestError:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise ServiceUnavailableError(
            "OAuth provider request failed", code="oauth_provider_unavailable"
        ) from exc


class OAuthProvider:
    """Base OAuth2 + PKCE provider."""

    name: str = ""
    authorize_url: str = ""
    token_url: str = ""
    userinfo_url: str = ""
    scopes: tuple[str, ...] = ()

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self._http_client = http_client

    def build_authorize_url(
        self,
        *,
        redirect_uri: str,
        state: str,
        code_challenge: str,
    ) -> str:
        """Build the provider authorization URL with PKCE S256 challenge."""
        params = {
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(self.scopes),
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        return f"{self.authorize_url}?{urllib.parse.urlencode(params)}"

    async def exchange_code(
        self,
        *,
        code: str,
        redirect_uri: str,
        code_verifier: str,
    ) -> dict[str, Any]:
        """Exchange an authorization ``code`` and PKCE ``code_verifier`` for tokens."""
        payload = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "code": code,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": code_verifier,
        }
        res = await _http_request_json(
            self.token_url,
            method="POST",
            data=payload,
            client=self._http_client,
        )
        if not isinstance(res, dict) or "access_token" not in res:
            raise BadRequestError("OAuth token exchange failed", code="oauth_token_error")
        return res

    async def fetch_userinfo(self, access_token: str) -> OAuthUserProfile:
        """Fetch and normalize user profile info using ``access_token``."""
        raise NotImplementedError


class GoogleOAuthProvider(OAuthProvider):
    """Google OAuth2 / OpenID Connect provider with PKCE."""

    name = "google"
    authorize_url = "https://accounts.google.com/o/oauth2/v2/auth"
    token_url = "https://oauth2.googleapis.com/token"
    userinfo_url = "https://openidconnect.googleapis.com/v1/userinfo"
    scopes = ("openid", "email", "profile")

    async def fetch_userinfo(self, access_token: str) -> OAuthUserProfile:
        raw = await _http_request_json(
            self.userinfo_url,
            headers={"Authorization": f"Bearer {access_token}"},
            client=self._http_client,
        )
        if not isinstance(raw, dict) or not raw.get("sub"):
            raise BadRequestError("Invalid Google userinfo response", code="oauth_profile_error")
        return OAuthUserProfile(
            provider=self.name,
            provider_user_id=str(raw["sub"]),
            email=str(raw.get("email") or "").strip().lower(),
            email_verified=bool(raw.get("email_verified", False)),
            first_name=str(raw.get("given_name") or ""),
            last_name=str(raw.get("family_name") or ""),
            raw_profile=raw,
        )


class GitHubOAuthProvider(OAuthProvider):
    """GitHub OAuth2 provider with PKCE."""

    name = "github"
    authorize_url = "https://github.com/login/oauth/authorize"
    token_url = "https://github.com/login/oauth/access_token"
    userinfo_url = "https://api.github.com/user"
    emails_url = "https://api.github.com/user/emails"
    scopes = ("read:user", "user:email")

    async def fetch_userinfo(self, access_token: str) -> OAuthUserProfile:
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/vnd.github+json",
        }
        raw = await _http_request_json(
            self.userinfo_url,
            headers=headers,
            client=self._http_client,
        )
        if not isinstance(raw, dict) or raw.get("id") is None:
            raise BadRequestError("Invalid GitHub userinfo response", code="oauth_profile_error")

        email = str(raw.get("email") or "").strip().lower()
        email_verified = bool(email)
        if not email:
            emails_raw = await _http_request_json(
                self.emails_url,
                headers=headers,
                client=self._http_client,
            )
            if isinstance(emails_raw, list):
                primary = next(
                    (
                        item
                        for item in emails_raw
                        if isinstance(item, dict) and item.get("primary") and item.get("email")
                    ),
                    None,
                )
                chosen = primary or next(
                    (item for item in emails_raw if isinstance(item, dict) and item.get("email")),
                    None,
                )
                if chosen is not None:
                    email = str(chosen["email"]).strip().lower()
                    email_verified = bool(chosen.get("verified", False))

        full_name = str(raw.get("name") or "").strip()
        first_name, _, last_name = full_name.partition(" ")
        return OAuthUserProfile(
            provider=self.name,
            provider_user_id=str(raw["id"]),
            email=email,
            email_verified=email_verified,
            first_name=first_name,
            last_name=last_name,
            raw_profile=raw,
        )


def get_oauth_provider(name: str, settings: Settings) -> OAuthProvider:
    """Resolve and validate a configured OAuth provider by name."""
    normalized = name.strip().lower()
    if normalized == "google":
        if not settings.oauth_google_client_id or not settings.oauth_google_client_secret:
            raise ForbiddenError("Google OAuth is not configured", code="oauth_not_configured")
        return GoogleOAuthProvider(
            client_id=settings.oauth_google_client_id,
            client_secret=settings.oauth_google_client_secret,
        )
    if normalized == "github":
        if not settings.oauth_github_client_id or not settings.oauth_github_client_secret:
            raise ForbiddenError("GitHub OAuth is not configured", code="oauth_not_configured")
        return GitHubOAuthProvider(
            client_id=settings.oauth_github_client_id,
            client_secret=settings.oauth_github_client_secret,
        )
    raise BadRequestError(
        f"Unsupported OAuth provider: {name!r}", code="unsupported_oauth_provider"
    )


def _default_redirect_uri(request: Request, provider_name: str) -> str:
    explicit = request.query_params.get("redirect_uri", "").strip()
    if explicit:
        return explicit
    host = request.host or "localhost"
    return f"{request.scheme}://{host}/api/auth/oauth/{provider_name}/callback"


class OAuthBeginView(APIView):
    """Initiate OAuth2 + PKCE authorization redirect (or JSON authorize URL)."""

    permission_classes = (AllowAny,)

    async def get(self, request: Request, **kwargs: Any) -> Response:
        settings = request.app.settings if request.app is not None else Settings()
        provider_name = str(
            kwargs.get("provider")
            or request.path_params.get("provider")
            or request.query_params.get("provider")
            or ""
        )
        if not provider_name:
            raise BadRequestError("OAuth provider is required")

        provider = get_oauth_provider(provider_name, settings)
        redirect_uri = _default_redirect_uri(request, provider.name)
        verifier, challenge = generate_pkce_pair()
        state = sign_oauth_state(
            {
                "provider": provider.name,
                "code_verifier": verifier,
                "redirect_uri": redirect_uri,
                "nonce": generate_token(16),
            },
            settings.secret_key,
        )
        authorize_url = provider.build_authorize_url(
            redirect_uri=redirect_uri,
            state=state,
            code_challenge=challenge,
        )
        if (
            request.query_params.get("format") == "json"
            or "application/json" in request.headers.get("accept", "").lower()
        ):
            return JSONResponse({"authorize_url": authorize_url, "state": state})
        return RedirectResponse(authorize_url, status_code=302)


class OAuthCallbackView(APIView):
    """Handle OAuth2 PKCE callback, link/create user account, and issue session cookie."""

    permission_classes = (AllowAny,)
    session_manager = SessionManager()

    async def get(self, request: Request, **kwargs: Any) -> Response:
        app = request.app
        settings = app.settings if app is not None else Settings()
        db = _resolve_default_db_or_none(app.db if app is not None else None)
        if db is None:
            raise ServiceUnavailableError("Database is not configured")
        redis = app.redis if app is not None else None

        provider_name = str(
            kwargs.get("provider")
            or request.path_params.get("provider")
            or request.query_params.get("provider")
            or ""
        )
        code = request.query_params.get("code", "").strip()
        state = request.query_params.get("state", "").strip()
        if not provider_name or not code or not state:
            raise BadRequestError("Missing OAuth callback parameters")

        provider = get_oauth_provider(provider_name, settings)
        state_data = unsign_oauth_state(state, settings.secret_key)
        if state_data.get("provider") != provider.name:
            raise BadRequestError("OAuth provider mismatch", code="invalid_oauth_state")

        code_verifier = str(state_data.get("code_verifier") or "")
        redirect_uri = str(
            state_data.get("redirect_uri") or _default_redirect_uri(request, provider.name)
        )
        if not code_verifier:
            raise BadRequestError(
                "Missing PKCE verifier in OAuth state", code="invalid_oauth_state"
            )

        token_data = await provider.exchange_code(
            code=code,
            redirect_uri=redirect_uri,
            code_verifier=code_verifier,
        )
        profile = await provider.fetch_userinfo(str(token_data["access_token"]))

        account = (
            await OAuthAccount.objects.filter(
                provider=provider.name,
                provider_user_id=profile.provider_user_id,
            )
            .select_related("user")
            .first(db=db)
        )

        user: User | None = None
        if account is not None:
            user = account.user
            if user is None and account.user_id:
                user = await User.objects.filter(id=account.user_id).first(db=db)
        else:
            if profile.email and profile.email_verified:
                user = await User.objects.filter(email__iexact=profile.email).first(db=db)
            if user is None:
                if not settings.auth_allow_registration:
                    raise ForbiddenError("Registration is disabled", code="registration_disabled")
                if not profile.email:
                    raise BadRequestError(
                        "OAuth provider did not return an email address",
                        code="oauth_email_missing",
                    )
                user = User(
                    email=profile.email,
                    first_name=profile.first_name[:50],
                    last_name=profile.last_name[:50],
                    is_active=True,
                    email_verified_at=utc_now() if profile.email_verified else None,
                )
                await user.save(db=db)

            await OAuthAccount.objects.create(
                db=db,
                user=user,
                provider=provider.name,
                provider_user_id=profile.provider_user_id,
                email=profile.email,
                raw_profile=profile.raw_profile,
            )

        if user is None or not user.is_active:
            raise ForbiddenError("Account is disabled", code="account_disabled")

        now = utc_now()
        user.last_login = now
        await User.objects.filter(id=user.pk).update(db=db, last_login=now)

        if request.session is not None:
            await self.session_manager.revoke_session(request.session, db=db, redis=redis)

        session, raw_token = await self.session_manager.create_session(
            user,
            request=request,
            db=db,
            redis=redis,
            settings=settings,
        )
        request.user = user
        request.session = session

        await user_logged_in.send_robust(
            OAuthCallbackView,
            request=request,
            user=user,
            session=session,
        )

        response = JSONResponse({"user": serialize_user(user)})
        self.session_manager.set_session_cookie(response, raw_token, settings=settings)
        return response


__all__ = [
    "GitHubOAuthProvider",
    "GoogleOAuthProvider",
    "OAuthBeginView",
    "OAuthCallbackView",
    "OAuthProvider",
    "OAuthUserProfile",
    "generate_pkce_pair",
    "get_oauth_provider",
    "sign_oauth_state",
    "unsign_oauth_state",
]
