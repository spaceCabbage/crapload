"""Unit tests for crapload.utils (ULID, crypto) and crapload.config."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from crapload.config import ConfigError, Settings, load_env_file, parse_env_content
from crapload.utils import (
    SignatureError,
    SignatureExpired,
    generate_token,
    generate_ulid,
    hash_password,
    is_valid_ulid,
    sha256_hex,
    sign_value,
    ulid_timestamp_ms,
    unsign_value,
    verify_password,
)


def test_ulid_generation_validation_and_timestamp() -> None:
    ts = 1_700_000_000_123
    ulid = generate_ulid(timestamp_ms=ts)
    assert len(ulid) == 26
    assert is_valid_ulid(ulid)
    assert is_valid_ulid(ulid.lower())
    assert ulid_timestamp_ms(ulid) == ts


def test_ulid_monotonic_ordering_within_same_millisecond() -> None:
    ts = 1_800_000_000_000
    generated = [generate_ulid(timestamp_ms=ts) for _ in range(25)]
    assert all(ulid_timestamp_ms(u) == ts for u in generated)
    assert generated == sorted(generated)
    assert len(set(generated)) == len(generated)


@pytest.mark.parametrize(
    "bad_ulid",
    [
        "",
        "short",
        "0" * 27,
        "01ARZ3NDEKTSV4RRFFQ69G5FAI",  # 'I' is not in Crockford Base32
        "01ARZ3NDEKTSV4RRFFQ69G5FAL",  # 'L' is invalid
        "01ARZ3NDEKTSV4RRFFQ69G5FAO",  # 'O' is invalid
        "01ARZ3NDEKTSV4RRFFQ69G5FAU",  # 'U' is invalid
        "8" + ("0" * 25),  # > 48-bit timestamp overflow
    ],
)
def test_ulid_invalid_inputs(bad_ulid: str) -> None:
    assert not is_valid_ulid(bad_ulid)
    with pytest.raises(ValueError, match="Invalid ULID"):
        ulid_timestamp_ms(bad_ulid)


def test_ulid_non_string_and_timestamp_bounds() -> None:
    assert not is_valid_ulid(12345)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        generate_ulid(timestamp_ms=-1)
    with pytest.raises(ValueError):
        generate_ulid(timestamp_ms=1 << 48)


def test_password_hashing_and_verification() -> None:
    encoded = hash_password("correct-horse-battery-staple", n=2**10)
    assert encoded.startswith("scrypt$1024$8$1$")
    assert verify_password("correct-horse-battery-staple", encoded)
    assert not verify_password("wrong-password", encoded)
    assert not verify_password("", encoded)


@pytest.mark.parametrize(
    "malformed",
    [
        "",
        "pbkdf2_sha256$100$abc$def",
        "scrypt$1024$8$1$only_five",
        "scrypt$notint$8$1$AAAA$BBBB",
        "scrypt$1$8$1$AAAA$BBBB",
        "scrypt$1024$8$1$!!!$BBBB",
        "scrypt$1024$8$1$$",
    ],
)
def test_verify_password_rejects_malformed_hashes(malformed: str) -> None:
    assert not verify_password("anything", malformed)


def test_hash_password_empty_raises_value_error() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        hash_password("")


def test_generate_token_and_sha256_hex() -> None:
    t1 = generate_token()
    t2 = generate_token()
    assert t1 != t2
    assert len(t1) >= 32
    assert len(generate_token(16)) < len(generate_token(48))

    expected = "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
    assert sha256_hex("hello") == expected
    assert sha256_hex(b"hello") == expected


def test_sign_and_unsign_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("crapload.utils.crypto.time.time", lambda: 1_700_000_000.0)
    secret = "super-secret-test-key"
    signed = sign_value("user-42", secret, salt="session")
    assert unsign_value(signed, secret, salt="session") == "user-42"

    # Tampered payload or signature or wrong salt/secret
    parts = signed.split(".")
    assert len(parts) == 3
    tampered_sig = f"{parts[0]}.{parts[1]}.{'A' * len(parts[2])}"
    with pytest.raises(SignatureError):
        unsign_value(tampered_sig, secret, salt="session")
    with pytest.raises(SignatureError):
        unsign_value(f"dGFtcGVy.{parts[1]}.{parts[2]}", secret, salt="session")
    with pytest.raises(SignatureError):
        unsign_value(signed, secret, salt="wrong-salt")
    with pytest.raises(SignatureError):
        unsign_value(signed, "wrong-secret", salt="session")
    with pytest.raises(SignatureError):
        unsign_value("not-a-valid-signed-value", secret)

    # Expiration with max_age=0 when clock advances by 1 second
    monkeypatch.setattr("crapload.utils.crypto.time.time", lambda: 1_700_000_001.0)
    with pytest.raises(SignatureExpired):
        unsign_value(signed, secret, salt="session", max_age=0)


def test_parse_env_content() -> None:
    content = """
    # Leading comment
    APP_NAME=crapload
    export PORT = 9000 # inline comment
    DOUBLE="hello\\nworld # not a comment"
    SINGLE='raw # value\\n'
    UNQUOTED=foo#bar # trailing comment
    MALFORMED_LINE_WITHOUT_EQUALS
    EMPTY=
    """
    parsed = parse_env_content(content)
    assert parsed == {
        "APP_NAME": "crapload",
        "PORT": "9000",
        "DOUBLE": "hello\nworld # not a comment",
        "SINGLE": "raw # value\\n",
        "UNQUOTED": "foo#bar",
        "EMPTY": "",
    }


def test_load_env_file_respects_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("CRAPLOAD_TEST_A=from_file\nCRAPLOAD_TEST_B=from_file\n", encoding="utf-8")

    monkeypatch.setenv("CRAPLOAD_TEST_A", "existing")
    monkeypatch.delenv("CRAPLOAD_TEST_B", raising=False)

    loaded = load_env_file(env_file, override=False)
    assert loaded == {"CRAPLOAD_TEST_A": "from_file", "CRAPLOAD_TEST_B": "from_file"}
    assert os.environ["CRAPLOAD_TEST_A"] == "existing"
    assert os.environ["CRAPLOAD_TEST_B"] == "from_file"

    load_env_file(env_file, override=True)
    assert os.environ["CRAPLOAD_TEST_A"] == "from_file"
    assert load_env_file(tmp_path / "missing.env") == {}


def test_settings_from_env_merges_dotenv_and_env_staging(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in (
        "PROJECT_NAME",
        "ENVIRONMENT",
        "DEBUG",
        "DOMAIN",
        "SECRET_KEY",
        "SERVER_PORT",
        "ENABLED_MODULES",
    ):
        monkeypatch.delenv(var, raising=False)

    (tmp_path / ".env").write_text(
        "\n".join(
            [
                "PROJECT_NAME=myapp",
                "ENVIRONMENT=staging",
                "DOMAIN=base.example.com",
                "SECRET_KEY=base-secret-not-strong-enough",
                "SERVER_PORT=8000",
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / ".env.staging").write_text(
        "\n".join(
            [
                "DOMAIN=staging.example.com",
                "SECRET_KEY=staging-secret-key-with-more-than-32-chars",
                "SERVER_PORT=8443",
                "ENABLED_MODULES=auth,rbac,sessions",
            ]
        ),
        encoding="utf-8",
    )

    settings = Settings.from_env(base_dir=tmp_path)
    assert settings.project_name == "myapp"
    assert settings.environment == "staging"
    assert settings.debug is False
    assert settings.domain == "staging.example.com"
    assert settings.server_port == 8443
    assert settings.enabled_modules == ["auth", "rbac", "sessions"]
    assert settings.allowed_hosts == ["staging.example.com"]
    assert settings.trusted_origins == ["https://staging.example.com"]
    settings.validate()


def test_settings_validate_rules() -> None:
    # Development passes even with default insecure key and localhost
    dev = Settings(environment="development")
    dev.validate()

    # Invalid environment fails
    with pytest.raises(ConfigError, match="Invalid ENVIRONMENT"):
        Settings(environment="qa").validate()

    # Staging fails on default/weak secret_key
    with pytest.raises(ConfigError, match="SECRET_KEY"):
        Settings(environment="staging", secret_key="crapload-insecure-dev-key-change-me").validate()
    with pytest.raises(ConfigError, match="SECRET_KEY"):
        Settings(environment="staging", secret_key="too-short").validate()

    # Production fails on weak secret_key or localhost domain
    strong_key = "x" * 32
    with pytest.raises(ConfigError, match="SECRET_KEY"):
        Settings(
            environment="production", domain="app.example.com", secret_key="changeme"
        ).validate()
    with pytest.raises(ConfigError, match="DOMAIN"):
        Settings(environment="production", domain="localhost", secret_key=strong_key).validate()
    with pytest.raises(ConfigError, match="DOMAIN"):
        Settings(environment="production", domain="", secret_key=strong_key).validate()

    # Production passes with strong key and non-localhost domain
    prod = Settings(
        environment="production",
        domain="app.example.com",
        secret_key=strong_key,
    )
    prod.validate()
