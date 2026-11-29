"""Phase 6 verification: cryptography hardening, httpx pooling, PubSub, starter security, packaging."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import secrets
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from crapload.ai.client import AIClient
from crapload.auth.passkeys import (
    generate_p256_keypair,
    p256_public_key_from_private,
    sign_es256,
    verify_es256,
    verify_rs256,
)
from crapload.billing.stripe import StripeClient
from crapload.config import Settings
from crapload.db.pool import DatabasePool
from crapload.inertia.ssr import BunSSRClient
from crapload.orm.fields import EncryptedField
from crapload.pwa.push import (
    PushSubscription,
    WebPushService,
    decrypt_webpush_payload,
    encrypt_webpush_payload,
)
from crapload.rbac import User
from crapload.redis import RedisClient, RedisPubSub
from crapload.scaffold import scaffold_project, upgrade_client_package
from crapload.testing import TestClient
from crapload.utils.crypto import (
    _b64url_encode,
    _ctr_keystream,
    _derive_aead_keys,
    _xor_bytes,
    decrypt_value,
    encrypt_value,
)
from crapload.ws.hub import ChannelHub


def _build_legacy_v1_token(plaintext: str, secret: str, salt: str = "field") -> str:
    enc_key, mac_key = _derive_aead_keys(secret, salt)
    nonce = secrets.token_bytes(16)
    pt_bytes = plaintext.encode("utf-8")
    ct_bytes = _xor_bytes(pt_bytes, _ctr_keystream(enc_key, nonce, len(pt_bytes)))
    mac = hmac.new(
        mac_key,
        b"enc$v1|" + salt.encode("utf-8") + b"|" + nonce + ct_bytes,
        hashlib.sha256,
    ).digest()
    return f"enc$v1${_b64url_encode(nonce)}${_b64url_encode(ct_bytes)}${_b64url_encode(mac)}"


def test_encrypted_field_aes256gcm_and_legacy_v1_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "phase6-super-secret-key-for-testing-only"
    monkeypatch.setenv("PHASE6_FIELD_KEY", secret)
    field = EncryptedField(key_env="PHASE6_FIELD_KEY")
    active_secret = field._resolve_key()

    v2_token = encrypt_value("api-key-123", active_secret, salt="field:")
    assert v2_token.startswith("enc$v2$")
    assert decrypt_value(v2_token, active_secret, salt="field:") == "api-key-123"
    assert field.to_db("api-key-123").startswith("enc$v2$")
    assert field.from_db(v2_token) == "api-key-123"

    # Legacy enc$v1$ HMAC+XOR tokens must remain transparently readable
    v1_token = _build_legacy_v1_token("legacy-secret-xyz", active_secret, "field:")
    assert v1_token.startswith("enc$v1$")
    assert decrypt_value(v1_token, active_secret, salt="field:") == "legacy-secret-xyz"
    assert field.from_db(v1_token) == "legacy-secret-xyz"


def test_webauthn_openssl_p256_and_rs256() -> None:
    pub_bytes, priv_bytes = generate_p256_keypair()
    priv_int = int.from_bytes(priv_bytes, "big")
    assert len(pub_bytes) == 65
    assert p256_public_key_from_private(priv_int) == pub_bytes

    x = int.from_bytes(pub_bytes[1:33], "big")
    y = int.from_bytes(pub_bytes[33:65], "big")
    message = b"webauthn-client-data-challenge-bytes"
    sig = sign_es256(message, priv_int)
    assert verify_es256(message, sig, x, y) is True
    assert verify_es256(b"tampered", sig, x, y) is False

    rsa_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rsa_pub_nums = rsa_priv.public_key().public_numbers()
    rsa_sig = rsa_priv.sign(message, padding.PKCS1v15(), hashes.SHA256())
    assert verify_rs256(message, rsa_sig, rsa_pub_nums.n, rsa_pub_nums.e) is True
    assert verify_rs256(b"tampered", rsa_sig, rsa_pub_nums.n, rsa_pub_nums.e) is False


async def test_webpush_rfc8291_encryption_and_httpx_transport() -> None:
    ua_priv = ec.generate_private_key(ec.SECP256R1())
    ua_pub = ua_priv.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    auth_secret = secrets.token_bytes(16)

    p256dh_b64 = base64.urlsafe_b64encode(ua_pub).rstrip(b"=").decode("ascii")
    auth_b64 = base64.urlsafe_b64encode(auth_secret).rstrip(b"=").decode("ascii")

    plaintext = b'{"title":"Hello","body":"RFC8291 encrypted"}'
    ciphertext = encrypt_webpush_payload(plaintext, p256dh=p256dh_b64, auth_secret=auth_b64)
    ua_priv_bytes = ua_priv.private_numbers().private_value.to_bytes(32, "big")
    decrypted = decrypt_webpush_payload(
        ciphertext,
        ua_private_key=ua_priv_bytes,
        auth_secret=auth_secret,
    )
    assert decrypted == plaintext

    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = {k.lower(): v for k, v in request.headers.items()}
        captured["content"] = request.content
        return httpx.Response(201, text="")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        vapid_pub, vapid_priv = generate_p256_keypair()
        vapid_priv_b64 = base64.urlsafe_b64encode(vapid_priv).rstrip(b"=").decode("ascii")
        vapid_pub_b64 = base64.urlsafe_b64encode(vapid_pub).rstrip(b"=").decode("ascii")
        service = WebPushService(
            public_key=vapid_pub_b64,
            private_key=vapid_priv_b64,
            subject="mailto:push@example.test",
            http_client=client,
        )
        sub = PushSubscription(
            endpoint="https://push.example.test/sub/abc",
            p256dh=p256dh_b64,
            auth_secret=auth_b64,
        )
        status = await service.send_push(sub, {"title": "Alert"}, encrypt=True)

    assert status == 201
    assert captured["headers"].get("content-encoding") == "aes128gcm"
    assert "authorization" in captured["headers"]
    assert captured["content"] != b'{"title":"Alert"}'


async def test_database_pool_acquire_timeout_and_per_pool_tx_isolation() -> None:
    pool_a = DatabasePool("postgresql://user:pass@localhost:5432/db_a", min_size=1, max_size=2)
    pool_b = DatabasePool("postgresql://user:pass@localhost:5432/db_b", min_size=1, max_size=2)
    assert pool_a._tx_conn_var is not pool_b._tx_conn_var

    sentinel_conn: Any = object()
    token = pool_a._tx_conn_var.set(sentinel_conn)
    try:
        async with pool_a.acquire(timeout=1.5) as conn:
            assert conn is sentinel_conn
        assert pool_b._tx_conn_var.get() is None
    finally:
        pool_a._tx_conn_var.reset(token)

    with pytest.raises(ValueError):
        DatabasePool("postgresql://user:pass@localhost:5432/db_a", timeout=0)

    await pool_a.close()
    with pytest.raises(RuntimeError):
        async with pool_a.acquire(timeout=1.0):
            pass


async def test_httpx_mock_transports_for_stripe_ai_and_ssr() -> None:
    def stripe_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"id": "cs_test_123", "url": "https://checkout.stripe.test"}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(stripe_handler)) as http_client:
        stripe = StripeClient("sk_test_123", http_client=http_client)
        session = await stripe.create_checkout_session(
            price_id="price_123",
            customer="cus_123",
            success_url="https://app.test/ok",
            cancel_url="https://app.test/cancel",
        )
        assert session["id"] == "cs_test_123"

    class _SSEStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n'
            yield b'data: {"choices":[{"delta":{"content":"lo!"}}]}\n\n'
            yield b"data: [DONE]\n\n"

    def ai_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_SSEStream(),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ai_handler)) as ai_http:
        ai = AIClient(provider="openai", api_key="sk-ai", http_client=ai_http)
        chunks = [
            chunk.delta async for chunk in ai.stream([{"role": "user", "content": "Say hello"}])
        ]
        assert "".join(chunks) == "Hello!"

    def ssr_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"html": "<div>SSR Ready</div>", "head": "<meta name='x'>"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(ssr_handler)) as ssr_http:
        ssr = BunSSRClient("http://ssr.local:13714/render", enabled=True, http_client=ssr_http)
        rendered = await ssr.render({"component": "HomePage", "props": {}})
        assert rendered is not None
        assert rendered.html == "<div>SSR Ready</div>"


async def test_redis_pubsub_and_channel_hub_incremental_subscriptions() -> None:
    written_frames: list[bytes] = []

    class _FakeWriter:
        def write(self, data: bytes) -> None:
            written_frames.append(data)

        async def drain(self) -> None:
            pass

    class _FakePubSubConn:
        def __init__(self) -> None:
            self.is_closing = False
            self.reader = asyncio.StreamReader()
            self.writer = _FakeWriter()

        async def close(self) -> None:
            self.is_closing = True
            self.reader.feed_eof()

    fake_conn = _FakePubSubConn()
    redis = RedisClient("redis://localhost:6379/0")

    async def _fake_open_conn():
        return fake_conn

    redis._open_connection = _fake_open_conn  # type: ignore[method-assign]
    pubsub = redis.pubsub()
    assert isinstance(pubsub, RedisPubSub)

    await pubsub.subscribe("room:1")
    fake_conn.reader.feed_data(
        b'*3\r\n$7\r\nmessage\r\n$6\r\nroom:2\r\n$17\r\n{"hello":"world"}\r\n'
    )

    received: list[tuple[str, Any]] = []

    async def _consume() -> None:
        await pubsub.subscribe("room:2")
        async for ch, payload in pubsub.listen():
            received.append((ch, payload))
            await pubsub.unsubscribe("room:1")
            await pubsub.close()
            break

    await asyncio.wait_for(_consume(), timeout=2.0)
    assert received == [("room:2", '{"hello":"world"}')]
    joined = b"".join(written_frames)
    assert b"SUBSCRIBE" in joined
    assert b"room:1" in joined
    assert b"room:2" in joined
    assert b"UNSUBSCRIBE" in joined

    hub = ChannelHub()
    ws_stub = object()
    await hub.subscribe("projects", ws_stub)
    await hub.subscribe("notes", ws_stub)
    assert hub.subscribers("projects") == [ws_stub]
    await hub.unsubscribe("projects", ws_stub)
    assert hub.subscribers("projects") == []
    assert hub.subscribers("notes") == [ws_stub]


async def test_starter_ai_assist_requires_auth_and_throttles() -> None:
    from starter.server.app import create_app

    settings = Settings(environment="development", debug=True, secret_key="x" * 40)
    app = create_app(settings=settings, auto_connect=False)
    async with TestClient(app, auto_csrf=True) as client:
        page_resp = await client.get("/login")
        csrf = page_resp.cookies["csrftoken"].value if "csrftoken" in page_resp.cookies else ""
        unauth = await client.post(
            "/api/ai/assist",
            headers={"X-CSRF-Token": csrf, "Sec-Fetch-Site": "same-origin"},
            json={"prompt": "Hello"},
        )
        assert unauth.status_code == 401

    # Authenticated requests work and respect ScopedRateThrottle ("20/min")
    async def _attach_test_user(request: Any, call_next: Any) -> Any:
        request.user = User(id="01TESTUSER0000000000000001", email="dev@example.com")
        return await call_next(request)

    app.middleware.append(_attach_test_user)

    async with TestClient(app, auto_csrf=True) as authed_client:
        page_resp = await authed_client.get("/login")
        csrf = page_resp.cookies["csrftoken"].value if "csrftoken" in page_resp.cookies else ""
        last_status = 0
        for _ in range(21):
            resp = await authed_client.post(
                "/api/ai/assist",
                headers={"X-CSRF-Token": csrf, "Sec-Fetch-Site": "same-origin"},
                json={"prompt": "Hello"},
            )
            last_status = resp.status_code
        assert last_status == 429


def test_standalone_scaffold_and_upgrade_client(tmp_path: Path) -> None:
    dest = scaffold_project("my_standalone_app", target_dir=tmp_path, with_git=False)
    assert dest == (tmp_path / "my_standalone_app").resolve()

    # Zero parent-monorepo coupling
    for rel in (
        "Dockerfile",
        "Dockerfile.ssr",
        "Dockerfile.caddy",
        "docker-stack.yml",
        "docker-stack.dev.yml",
        "Makefile",
    ):
        text = (dest / rel).read_text(encoding="utf-8")
        assert "../" not in text, f"{rel} must not contain ../ monorepo references"
        assert "chmod 777" not in text, f"{rel} must not use chmod 777"

    assert (dest / "client" / "vendor" / "crapload-client" / "package.json").is_file()
    prettier_cfg = json.loads((dest / "client" / ".prettierrc.json").read_text(encoding="utf-8"))
    assert prettier_cfg == {
        "semi": False,
        "singleQuote": True,
        "printWidth": 100,
        "trailingComma": "all",
    }
    pyproject_data = tomllib.loads((dest / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject_data["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == ["server"]
    assert pyproject_data["tool"]["pytest"]["ini_options"]["pythonpath"] == ["."]
    dev_deps = pyproject_data["dependency-groups"]["dev"]
    assert any(dep.startswith("pytest==") for dep in dev_deps)
    assert any(dep.startswith("pytest-asyncio==") for dep in dev_deps)
    assert any(dep.startswith("ruff==") for dep in dev_deps)
    ruff_bin = shutil.which("ruff")
    if ruff_bin is not None:
        fmt = subprocess.run(
            [ruff_bin, "format", "--check", str(dest / "server"), str(dest / "tests")],
            capture_output=True,
            text=True,
            check=False,
        )
        assert fmt.returncode == 0, fmt.stdout + fmt.stderr
        chk = subprocess.run(
            [ruff_bin, "check", str(dest / "server"), str(dest / "tests")],
            capture_output=True,
            text=True,
            check=False,
        )
        assert chk.returncode == 0, chk.stdout + chk.stderr
    make_bin = shutil.which("make")
    if make_bin is not None:
        help_res = subprocess.run(
            [make_bin, "-C", str(dest), "help"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert help_res.returncode == 0, help_res.stdout + help_res.stderr
        assert "Nothing to be done" not in help_res.stdout
        for cmd in (
            "make setup",
            "make deps",
            "make up",
            "make down",
            "make restart",
            "make restart-all",
            "make build-clean",
            "make logs",
            "make status",
            "make shell",
            "make doctor",
            "make makemigrations",
            "make check",
            "make deploy",
            "make swarm-up",
        ):
            assert cmd in help_res.stdout, f"Missing {cmd!r} in make help output"
        logs_help = subprocess.run(
            [make_bin, "-C", str(dest), "logs", "h"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert logs_help.returncode == 0, logs_help.stdout + logs_help.stderr
        assert "s=server" in logs_help.stdout and "w=worker" in logs_help.stdout
        for dry_args in (["logs", "sw"], ["restart", "sc"], ["build", "c", "clean"]):
            dry_res = subprocess.run(
                [make_bin, "-C", str(dest), "-n", *dry_args],
                capture_output=True,
                text=True,
                check=False,
            )
            assert dry_res.returncode == 0, dry_res.stdout + dry_res.stderr
    compose_dev_text = (dest / "docker-compose.dev.yml").read_text(encoding="utf-8")
    assert compose_dev_text.count("pull_policy: build") == 3
    dockerfile_text = (dest / "Dockerfile").read_text(encoding="utf-8")
    assert dockerfile_text.index(
        "RUN uv sync --no-dev --no-install-project"
    ) < dockerfile_text.index("COPY server ./server")
    pkg = json.loads((dest / "client" / "package.json").read_text(encoding="utf-8"))
    assert pkg["dependencies"]["@crapload/client"] == "file:./vendor/crapload-client"
    assert "ssr" in pkg["scripts"]

    res_vendor = upgrade_client_package(dest)
    assert res_vendor["mode"] == "vendored"

    res_rel = upgrade_client_package(dest, release="v0.1.0")
    assert res_rel["mode"] == "release"
    assert "v0.1.0" in res_rel["spec"]
    pkg_after = json.loads((dest / "client" / "package.json").read_text(encoding="utf-8"))
    assert pkg_after["dependencies"]["@crapload/client"] == res_rel["spec"]
