"""Phase 3 tests: Auth, Cookie/PAT Sessions, Passkeys, OAuth2 PKCE, Workspaces, i18n, PWA, and env port overrides."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import timedelta
from typing import Any

import pytest

from crapload.auth import (
    EmailToken,
    GitHubOAuthProvider,
    GoogleOAuthProvider,
    LoginView,
    LogoutView,
    MagicLinkRequestView,
    MagicLinkVerifyView,
    OAuthBeginView,
    PasskeyService,
    PasswordResetConfirmView,
    PasswordResetRequestView,
    PersonalAccessToken,
    ProfileView,
    RegisterView,
    Session,
    SessionManager,
    SessionsView,
    decode_cbor,
    generate_pkce_pair,
    parse_cose_key,
    sign_oauth_state,
    unsign_oauth_state,
)
from crapload.auth.passkeys import b64url_encode, generate_p256_keypair, sign_es256, verify_es256
from crapload.config import Settings
from crapload.http import CraploadApp, Router, path
from crapload.i18n import I18nCatalog, is_rtl, negotiate_locale
from crapload.orm.fields import utc_now
from crapload.pwa import ManifestView, ServiceWorkerView, WebPushService, generate_vapid_keypair
from crapload.rbac import User
from crapload.signals import user_logged_in, user_logged_out, user_login_failed
from crapload.testing import TestClient
from crapload.utils.crypto import sha256_hex, sign_value
from crapload.workspaces import (
    Workspace,
    WorkspaceListCreateView,
    WorkspaceMember,
    WorkspaceMiddleware,
    WorkspaceSwitchView,
)


class _InMemoryDB:
    """Minimal in-memory fake DatabasePool supporting Phase 3 SQL queries cleanly."""

    def __init__(self) -> None:
        self.tables: dict[str, list[dict[str, Any]]] = {
            "rbac_users": [],
            "auth_sessions": [],
            "auth_personal_access_tokens": [],
            "auth_email_tokens": [],
            "workspaces_workspaces": [],
            "workspaces_workspace_members": [],
        }

    def _rows(self, table: str) -> list[dict[str, Any]]:
        return self.tables.setdefault(table, [])

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def ping(self) -> bool:
        return True

    async def execute(self, sql: str, params: tuple[Any, ...] | list[Any] | None = None) -> int:
        args = list(params or [])
        if sql.startswith("UPDATE "):
            table = sql.split('"')[1]
            set_part, where_part = sql.split(" SET ", 1)[1].split(" WHERE ", 1)
            set_cols = [s.split("=")[0].strip().strip('"') for s in set_part.split(",")]
            set_vals = args[: len(set_cols)]
            where_args = args[len(set_cols) :]
            updated = 0
            for row in self._rows(table):
                if self._matches_where(row, where_part, where_args):
                    for col, val in zip(set_cols, set_vals, strict=False):
                        row[col] = val
                    updated += 1
            return updated
        return 0

    def _matches_where(self, row: dict[str, Any], where_part: str, args: list[Any]) -> bool:
        arg_idx = 0
        clauses = [c.strip() for c in where_part.split(" AND ")]
        for clause in clauses:
            clean = clause.strip()
            while clean.startswith("(") and clean.endswith(")"):
                clean = clean[1:-1].strip()
            if " IS NULL" in clean:
                col = clean.split(" IS NULL", 1)[0].split('"')[-2]
                if row.get(col) is not None:
                    return False
            elif "= LOWER(%s" in clean or "= %s" in clean:
                col = clean.split("=", 1)[0].split('"')[-2]
                expected = args[arg_idx]
                arg_idx += 1
                val = row.get(col)
                if "LOWER(" in clean:
                    if str(val or "").lower() != str(expected or "").lower():
                        return False
                elif val != expected:
                    return False
            elif "ILIKE %s" in clean:
                col = clean.split("ILIKE", 1)[0].split('"')[-2]
                expected = str(args[arg_idx] or "").strip("%").lower()
                arg_idx += 1
                if expected not in str(row.get(col) or "").lower():
                    return False
        return True

    async def fetchone(
        self, sql: str, params: tuple[Any, ...] | list[Any] | None = None
    ) -> dict[str, Any] | None:
        args = list(params or [])
        if sql.startswith("INSERT INTO "):
            table = sql.split('"')[1]
            cols_segment = sql.split("(", 1)[1].split(")", 1)[0]
            cols = [c.strip().strip('"') for c in cols_segment.split(",")]
            row = dict(zip(cols, args, strict=False))
            self._rows(table).append(row)
            return dict(row)

        if sql.startswith("UPDATE "):
            table = sql.split('"')[1]
            set_part = sql.split(" SET ", 1)[1].split(" WHERE ", 1)[0]
            assignments = [s.split("=")[0].strip().strip('"') for s in set_part.split(",")]
            pk = args[-1]
            for row in self._rows(table):
                if row.get("id") == pk:
                    for col, val in zip(assignments, args[:-1], strict=False):
                        row[col] = val
                    return dict(row)
            return None

        rows = await self.fetchall(sql, params)
        return rows[0] if rows else None

    async def fetchall(
        self, sql: str, params: tuple[Any, ...] | list[Any] | None = None
    ) -> list[dict[str, Any]]:
        args = list(params or [])
        table = sql.split(" FROM ", 1)[1].split('"')[1]
        rows = [dict(r) for r in self._rows(table)]

        if " WHERE " in sql:
            where_part = sql.split(" WHERE ", 1)[1].split(" ORDER BY ", 1)[0].split(" LIMIT ", 1)[0]
            rows = [r for r in rows if self._matches_where(r, where_part, args)]

        return rows


def test_env_port_and_bind_overrides(tmp_path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "PROJECT_NAME=customapp",
                "ENVIRONMENT=staging",
                "DOMAIN=staging.example.com",
                "SECRET_KEY=" + "s" * 48,
                "BIND_IP=100.79.129.73",
                "SERVER_HOST=0.0.0.0",
                "SERVER_PORT=9100",
                "CLIENT_HOST=127.0.0.1",
                "CLIENT_PORT=5273",
                "SSR_PORT=4273",
                "POSTGRES_PORT=5432",
                "POSTGRES_HOST_PORT=15432",
                "REDIS_PORT=6379",
                "REDIS_HOST_PORT=16379",
                "CADDY_HTTP_PORT=8080",
                "CADDY_HTTPS_PORT=8443",
                "DEFAULT_LOCALE=he",
                "SUPPORTED_LOCALES=en,he,ar",
            ]
        ),
        encoding="utf-8",
    )

    s = Settings.from_env(base_dir=tmp_path, env_file=env_file)
    s.validate()
    assert s.bind_ip == "100.79.129.73"
    assert s.server_port == 9100
    assert s.client_port == 5273
    assert s.ssr_port == 4273
    assert s.postgres_port == 5432
    assert s.postgres_host_port == 15432
    assert s.redis_host_port == 16379
    assert s.caddy_http_port == 8080
    assert s.caddy_https_port == 8443
    assert s.auth_allow_registration is False
    assert s.auth_allow_password_reset is False
    assert s.auth_allow_magic_links is False
    assert s.default_locale == "he"
    assert s.supported_locales == ["en", "he", "ar"]


async def test_auth_cookie_sessions_pat_and_secure_toggles() -> None:
    db = _InMemoryDB()
    user = User(email="alice@example.com", first_name="Alice", last_name="Dev")
    user.set_password("very-strong-password-123")
    await user.save(db=db)  # type: ignore[arg-type]

    seen_signals: list[str] = []

    async def on_in(sender, **kwargs):
        seen_signals.append(f"in:{kwargs['user'].email}")

    async def on_out(sender, **kwargs):
        seen_signals.append(f"out:{kwargs['user'].email}")

    async def on_fail(sender, **kwargs):
        seen_signals.append(f"fail:{kwargs['email']}")

    user_logged_in.connect(on_in)
    user_logged_out.connect(on_out)
    user_login_failed.connect(on_fail)

    try:
        router = Router()
        router.add(path("/api/auth/login", LoginView.as_view(), name="login"))
        router.add(path("/api/auth/logout", LogoutView.as_view(), name="logout"))
        router.add(path("/api/auth/profile", ProfileView.as_view(), name="profile"))
        router.add(path("/api/auth/sessions", SessionsView.as_view(), name="sessions"))
        router.add(path("/api/auth/register", RegisterView.as_view(), name="register"))
        router.add(
            path(
                "/api/auth/password-reset",
                PasswordResetRequestView.as_view(),
                name="pw-reset",
            )
        )
        router.add(
            path(
                "/api/auth/password-reset/confirm",
                PasswordResetConfirmView.as_view(),
                name="pw-reset-confirm",
            )
        )
        router.add(path("/api/auth/magic-link", MagicLinkRequestView.as_view(), name="magic"))
        router.add(
            path("/api/auth/magic-link/verify", MagicLinkVerifyView.as_view(), name="magic-verify")
        )

        settings = Settings(environment="development", allowed_hosts=["localhost"])
        app = CraploadApp(settings=settings, router=router, db=db)  # type: ignore[arg-type]

        async with TestClient(app, auto_csrf=True) as client:
            client.set_cookie("csrftoken", sign_value("csrf", settings.secret_key, salt="csrf"))
            # Secure-by-default: register, password reset, magic links return 403 unless enabled
            reg_disabled = await client.post(
                "/api/auth/register",
                json={"email": "new@example.com", "password": "strong-password-999"},
            )
            assert reg_disabled.status_code == 403
            pw_disabled = await client.post(
                "/api/auth/password-reset", json={"email": "alice@example.com"}
            )
            assert pw_disabled.status_code == 403
            magic_disabled = await client.post(
                "/api/auth/magic-link", json={"email": "alice@example.com"}
            )
            assert magic_disabled.status_code == 403

            # Failed login emits signal and returns 401
            bad_login = await client.post(
                "/api/auth/login",
                json={"email": "alice@example.com", "password": "wrong-password"},
            )
            assert bad_login.status_code == 401
            assert "fail:alice@example.com" in seen_signals

            # Successful login sets HttpOnly cookie (raw token never stored in DB!)
            ok_login = await client.post(
                "/api/auth/login",
                json={"email": "alice@example.com", "password": "very-strong-password-123"},
            )
            assert ok_login.status_code == 200
            assert ok_login.json()["user"]["email"] == "alice@example.com"
            assert "crapload_session" in ok_login.cookies
            assert ok_login.cookies["crapload_session"]["httponly"] is True
            sess_rows = db._rows(Session._meta.table_name)
            assert len(sess_rows) == 1
            raw_cookie = ok_login.cookies["crapload_session"].value
            assert sess_rows[0]["token_hash"] == sha256_hex(raw_cookie)
            assert "in:alice@example.com" in seen_signals

            # Authenticated profile fetch & update via cookie
            prof = await client.get("/api/auth/profile")
            assert prof.status_code == 200
            assert prof.json()["email"] == "alice@example.com"

            # Sessions list
            sess_res = await client.get("/api/auth/sessions")
            assert sess_res.status_code == 200
            assert len(sess_res.json()["items"]) == 1

            # Personal Access Token auth works via Bearer
            mgr = SessionManager()
            pat, plaintext_pat = await mgr.create_personal_access_token(
                user,
                name="ci-token",
                scopes=["read"],
                db=db,  # type: ignore[arg-type]
            )
            assert plaintext_pat.startswith("pat_")
            assert pat.token_hash == sha256_hex(plaintext_pat)

            # Logout revokes cookie session
            out = await client.post("/api/auth/logout")
            assert out.status_code == 200
            assert "out:alice@example.com" in seen_signals
            assert (await client.get("/api/auth/profile")).status_code == 401

            # Bearer PAT still authenticates after cookie logout
            pat_prof = await client.get(
                "/api/auth/profile",
                headers={"Authorization": f"Bearer {plaintext_pat}"},
            )
            assert pat_prof.status_code == 200

            # Enabling registration & password reset works cleanly
            settings.auth_allow_registration = True
            settings.auth_allow_password_reset = True
            reg_ok = await client.post(
                "/api/auth/register",
                json={"email": "bob@example.com", "password": "bob-very-safe-password"},
            )
            assert reg_ok.status_code == 201
            assert reg_ok.json()["user"]["email"] == "bob@example.com"

            # Single-use password reset token confirmation
            reset_tok = EmailToken(
                user=user.pk,
                purpose="password_reset",
                token_hash=sha256_hex("reset-secret-1"),
                expires_at=utc_now() + timedelta(minutes=30),
            )
            await reset_tok.save(db=db)  # type: ignore[arg-type]
            confirm = await client.post(
                "/api/auth/password-reset/confirm",
                json={"token": "reset-secret-1", "new_password": "new-secure-password-789"},
            )
            assert confirm.status_code == 200
    finally:
        user_logged_in.disconnect(on_in)
        user_logged_out.disconnect(on_out)
        user_login_failed.disconnect(on_fail)


def test_passkeys_cbor_p256_and_oauth_pkce() -> None:
    # Minimal hand-encoded CBOR map {1: 2, 3: -7, -1: 1, -2: b'\x01'*32, -3: b'\x02'*32}
    pub_raw, priv_raw = generate_p256_keypair()
    priv_int = int.from_bytes(priv_raw, "big")
    x_bytes = pub_raw[1:33]
    y_bytes = pub_raw[33:65]
    cose_cbor = b"\xa5\x01\x02\x03\x26\x20\x01\x21\x58\x20" + x_bytes + b"\x22\x58\x20" + y_bytes
    decoded = decode_cbor(cose_cbor)
    assert decoded[1] == 2 and decoded[3] == -7
    parsed = parse_cose_key(cose_cbor)
    assert parsed["kty"] == "EC2"

    rp_id = "example.com"
    origin = "https://example.com"
    challenge = b64url_encode(b"challenge-bytes-1234567890")
    client_data = json.dumps(
        {"type": "webauthn.get", "challenge": challenge, "origin": origin}
    ).encode("utf-8")
    auth_data = hashlib.sha256(rp_id.encode("utf-8")).digest() + b"\x05" + (42).to_bytes(4, "big")
    signed_payload = auth_data + hashlib.sha256(client_data).digest()
    sig = sign_es256(signed_payload, priv_int)
    assert verify_es256(
        signed_payload,
        sig,
        int.from_bytes(x_bytes, "big"),
        int.from_bytes(y_bytes, "big"),
    )

    svc = PasskeyService()
    new_count = svc.verify_authentication(
        client_data_json=b64url_encode(client_data),
        authenticator_data=b64url_encode(auth_data),
        signature=b64url_encode(sig),
        public_key_cbor=cose_cbor,
        stored_sign_count=10,
        expected_challenge=challenge,
        expected_origin=origin,
        rp_id=rp_id,
    )
    assert new_count == 42

    # OAuth2 PKCE + signed state
    verifier, challenge_s256 = generate_pkce_pair()
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .decode("ascii")
        .rstrip("=")
    )
    assert challenge_s256 == expected

    state = sign_oauth_state({"provider": "github", "verifier": verifier}, "super-secret")
    assert unsign_oauth_state(state, "super-secret")["provider"] == "github"

    gh = GitHubOAuthProvider(client_id="cid", client_secret="csec")
    google = GoogleOAuthProvider(client_id="gid", client_secret="gsec")
    assert "code_challenge=" in gh.build_authorize_url(
        redirect_uri="https://example.com/cb", state=state, code_challenge=challenge_s256
    )
    assert "accounts.google.com" in google.build_authorize_url(
        redirect_uri="https://example.com/cb", state=state, code_challenge=challenge_s256
    )
    assert OAuthBeginView is not None


async def test_workspaces_i18n_and_pwa_vapid() -> None:
    db = _InMemoryDB()
    user = User(email="owner@example.com")
    user.set_password("owner-password-123")
    await user.save(db=db)  # type: ignore[arg-type]

    router = Router()
    router.add(path("/api/workspaces", WorkspaceListCreateView.as_view(), name="ws-list"))
    router.add(path("/api/workspaces/switch", WorkspaceSwitchView.as_view(), name="ws-switch"))
    router.add(path("/manifest.webmanifest", ManifestView.as_view(), name="manifest"))
    router.add(path("/sw.js", ServiceWorkerView.as_view(), name="sw"))

    settings = Settings(
        environment="development",
        allowed_hosts=["localhost"],
        default_locale="en",
        supported_locales=["en", "he", "fr"],
    )
    app = CraploadApp(settings=settings, router=router, db=db)  # type: ignore[arg-type]
    app.middleware.append(WorkspaceMiddleware())

    mgr = SessionManager()
    _, pat = await mgr.create_personal_access_token(user, name="ws", db=db)  # type: ignore[arg-type]

    async with TestClient(app, auto_csrf=True) as client:
        # Create workspace
        created = await client.post(
            "/api/workspaces",
            json={"name": "Acme Corp"},
            headers={"Authorization": f"Bearer {pat}"},
        )
        assert created.status_code == 201
        ws_id = created.json()["id"]
        assert Workspace._meta.table_name == "workspace"
        assert len(await WorkspaceMember.objects.all(db=db)) == 1  # type: ignore[arg-type]

        # Switch workspace & verify middleware resolves it on next request
        sw_res = await client.post(
            "/api/workspaces/switch",
            json={"workspace_id": ws_id},
            headers={"Authorization": f"Bearer {pat}"},
        )
        assert sw_res.status_code == 200
        assert sw_res.json()["workspace"]["slug"] == "acme-corp"

        # i18n RTL negotiation & PWA Manifest / Service Worker
        assert is_rtl("he-IL") is True
        assert is_rtl("en-US") is False
        assert negotiate_locale("fr-FR;q=0.8, he;q=0.9", ["en", "he", "fr"]) == "he"

        cat = I18nCatalog({"he": {"greet": "שלום {name}"}, "en": {"greet": "Hello {name}"}})
        assert cat.t("he", "greet", name="Yehuda") == "שלום Yehuda"

        manifest = await client.get(
            "/manifest.webmanifest",
            headers={"Accept-Language": "he-IL,he;q=0.9"},
        )
        assert manifest.status_code == 200
        assert manifest.json()["dir"] == "rtl"
        assert manifest.json()["lang"] == "he"

        sw_js = await client.get("/sw.js")
        assert sw_js.status_code == 200
        assert 'addEventListener("fetch"' in sw_js.text

    # VAPID ES256 keypair + JWT token generation
    pub_b64, priv_b64 = generate_vapid_keypair()
    vapid = WebPushService(
        public_key=pub_b64,
        private_key=priv_b64,
        subject="mailto:ops@example.com",
    )
    headers = vapid.build_vapid_headers("https://fcm.googleapis.com/fcm/send/abc")
    jwt_token = headers["Authorization"].split("t=", 1)[1].split(",", 1)[0]
    parts = jwt_token.split(".")
    assert len(parts) == 3
    header = json.loads(base64.urlsafe_b64decode(parts[0] + "==").decode("utf-8"))
    claims = json.loads(base64.urlsafe_b64decode(parts[1] + "==").decode("utf-8"))
    assert header["alg"] == "ES256"
    assert claims["aud"] == "https://fcm.googleapis.com"
    assert Session._meta.table_name == "session"
    assert PersonalAccessToken._meta.table_name == "personal_access_token"


@pytest.mark.parametrize("bad_env", ["staging", "production"])
def test_secure_defaults_remain_strict_in_prod(bad_env: str) -> None:
    s = Settings(environment=bad_env, domain="app.example.com", secret_key="z" * 48)
    s.validate()
    assert s.auth_allow_registration is False
    assert s.auth_allow_password_reset is False
    assert s.auth_allow_magic_links is False
