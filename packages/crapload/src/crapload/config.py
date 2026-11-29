"""Pure-stdlib configuration, .env parser, and validated Settings dataclass."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from crapload.version import VERSION

_EXPORT_PREFIX_RE = re.compile(r"^export\s+")
_VALID_ENVIRONMENTS = frozenset({"development", "staging", "production"})
_INSECURE_SECRET_KEYS = frozenset(
    {
        "",
        "crapload-insecure-dev-key-change-me",
        "changeme",
        "change-me",
        "secret",
        "dev",
        "default",
    }
)
_DEFAULT_ENABLED_MODULES = (
    "auth",
    "rbac",
    "sessions",
    "admin",
    "jobs",
    "email",
    "media",
    "notifications",
    "audit",
    "feature_flags",
    "fts",
    "pwa",
)
_DEFAULT_THROTTLE_RATES: dict[str, str] = {
    "anon": "60/m",
    "user": "300/m",
    "login": "10/m",
    "register": "5/h",
    "password_reset": "5/h",
}


class ConfigError(ValueError):
    """Raised when configuration values fail validation."""


def _parse_quoted_value(raw: str, quote_char: str) -> str:
    chars: list[str] = []
    escaped = False
    for ch in raw[1:]:
        if quote_char == '"':
            if escaped:
                escape_map = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}
                chars.append(escape_map.get(ch, ch))
                escaped = False
                continue
            if ch == "\\":
                escaped = True
                continue
        if ch == quote_char:
            return "".join(chars)
        chars.append(ch)
    return "".join(chars)


def _parse_unquoted_value(raw: str) -> str:
    for idx, ch in enumerate(raw):
        if ch == "#" and (idx == 0 or raw[idx - 1].isspace()):
            return raw[:idx].strip()
    return raw.strip()


def parse_env_content(content: str) -> dict[str, str]:
    """Parse ``.env`` text content into an ordered key/value dictionary."""
    result: dict[str, str] = {}
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        line = _EXPORT_PREFIX_RE.sub("", line, count=1).lstrip()
        if "=" not in line:
            continue
        raw_key, raw_value = line.split("=", 1)
        key = raw_key.strip()
        if not key:
            continue
        val = raw_value.lstrip()
        if val.startswith(('"', "'")):
            result[key] = _parse_quoted_value(val, val[0])
        else:
            result[key] = _parse_unquoted_value(val)
    return result


def load_env_file(path: Path | str, override: bool = False) -> dict[str, str]:
    """Load variables from an env file into ``os.environ`` and return them."""
    file_path = Path(path)
    if not file_path.is_file():
        return {}
    parsed = parse_env_content(file_path.read_text(encoding="utf-8"))
    for key, value in parsed.items():
        if override or key not in os.environ:
            os.environ[key] = value
    return parsed


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def _parse_bool(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_csv(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def _parse_throttle_rates(env: dict[str, str]) -> dict[str, str]:
    rates = dict(_DEFAULT_THROTTLE_RATES)
    raw_rates = env.get("THROTTLE_RATES", "").strip()
    if raw_rates:
        if raw_rates.startswith("{"):
            parsed = json.loads(raw_rates)
            if isinstance(parsed, dict):
                for k, v in parsed.items():
                    rates[str(k)] = str(v)
        else:
            for pair in raw_rates.split(","):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    if k.strip() and v.strip():
                        rates[k.strip()] = v.strip()
    for scope in _DEFAULT_THROTTLE_RATES:
        override = env.get(f"THROTTLE_{scope.upper()}", "").strip()
        if override:
            rates[scope] = override
    return rates


@dataclass
class Settings:
    """Typed framework settings loaded from ``.env`` files and environment variables."""

    project_name: str = "crapload"
    version: str = VERSION
    app_version: str = "0.1.0"
    environment: str = "development"
    debug: bool = True
    domain: str = "localhost"
    secret_key: str = "crapload-insecure-dev-key-change-me"
    base_dir: Path = field(default_factory=lambda: Path("."))
    multi_tenancy_enabled: bool = True

    server_host: str = "127.0.0.1"
    server_port: int = 8000
    bind_ip: str = "127.0.0.1"
    client_host: str = "127.0.0.1"
    client_port: int = 5173
    ssr_port: int = 4173
    num_proxies: int = 1

    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432
    postgres_host_port: int = None  # type: ignore[assignment]
    postgres_db: str = "crapload"
    postgres_user: str = "crapload"
    postgres_password: str = "crapload"
    database_pool_min: int = 2
    database_pool_max: int = 10

    redis_host: str = "127.0.0.1"
    redis_port: int = 6379
    redis_host_port: int = None  # type: ignore[assignment]
    redis_db: int = 0
    redis_password: str = ""

    caddy_http_port: int = 80
    caddy_https_port: int = 443

    log_level: str = "INFO"
    log_max_bytes: int = 10 * 1024 * 1024
    log_backup_count: int = 7

    allowed_hosts: list[str] = field(default_factory=list)
    trusted_origins: list[str] = field(default_factory=list)
    admin_allowed_ips: list[str] = field(default_factory=list)
    ts_serve_host: str = ""
    lan_host: str = ""
    tunnel_host: str = ""

    enabled_modules: list[str] = field(default_factory=lambda: list(_DEFAULT_ENABLED_MODULES))
    auth_allow_registration: bool = False
    auth_allow_password_reset: bool = False
    auth_allow_magic_links: bool = False
    session_ttl_seconds: int = 60 * 60 * 24 * 7

    passkey_rp_id: str = ""
    passkey_rp_name: str = ""

    oauth_google_client_id: str = ""
    oauth_google_client_secret: str = ""
    oauth_github_client_id: str = ""
    oauth_github_client_secret: str = ""

    vapid_public_key: str = ""
    vapid_private_key: str = ""
    vapid_subject: str = ""

    default_locale: str = "en"
    supported_locales: list[str] = field(default_factory=lambda: ["en"])

    throttle_rates: dict[str, str] = field(default_factory=lambda: dict(_DEFAULT_THROTTLE_RATES))
    openapi_enabled: bool = False
    metrics_token: str = ""

    ssr_url: str = ""
    ssr_enabled: bool = False

    resend_api_key: str = ""
    default_from_email: str = "noreply@localhost"
    email_backend: str = "auto"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_use_tls: bool = True

    media_backend: str = "auto"
    s3_endpoint: str = ""
    s3_bucket: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_region: str = "us-east-1"

    stripe_api_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_success_path: str = "/api/billing/success"
    stripe_cancel_path: str = "/billing/cancel"

    ai_provider: str = "gemini"
    ai_model: str = ""
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    gemini_api_key: str = ""
    ollama_base_url: str = "http://127.0.0.1:11434"

    field_encryption_key: str = ""
    cors_allowed_origins: list[str] = field(default_factory=list)
    cors_allow_credentials: bool = True
    auth_max_failed_logins: int = 5
    auth_lockout_seconds: int = 900
    maintenance_mode: bool = False
    max_request_body_bytes: int = 10 * 1024 * 1024
    strict_n1_check: bool = False

    alert_webhook_url: str = ""
    alert_slack_webhook_url: str = ""
    alert_discord_webhook_url: str = ""
    alert_telegram_bot_token: str = ""
    alert_telegram_chat_id: str = ""

    admin_enabled: bool = True

    deploy_target: str = "swarm"
    stack_name: str = "crapload"
    server_replicas: int = 1
    worker_replicas: int = 1
    ssr_replicas: int = 1
    uvicorn_workers: int = 1
    registry_host: str = "127.0.0.1"
    registry_port: int = 5000
    swarm_agent_url: str = ""
    swarm_agent_token: str = ""

    _data_dir: Path | None = field(default=None, repr=False)
    _logs_dir: Path | None = field(default=None, repr=False)
    _media_root: Path | None = field(default=None, repr=False)
    _static_root: Path | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.base_dir = Path(self.base_dir)
        self.environment = self.environment.strip().lower()
        if self.postgres_host_port is None:
            self.postgres_host_port = self.postgres_port
        if self.redis_host_port is None:
            self.redis_host_port = self.redis_port
        self.default_locale = self.default_locale.strip() or "en"
        if not self.supported_locales:
            self.supported_locales = [self.default_locale]
        if not self.allowed_hosts:
            if self.environment == "development":
                self.allowed_hosts = _dedupe([self.domain, "localhost", "127.0.0.1"])
            elif self.domain:
                self.allowed_hosts = [self.domain]
        if not self.trusted_origins:
            if self.environment == "development":
                self.trusted_origins = _dedupe(
                    [
                        f"http://{self.domain}:{self.server_port}",
                        f"https://{self.domain}",
                        f"http://localhost:{self.server_port}",
                        f"http://127.0.0.1:{self.server_port}",
                    ]
                )
            elif self.domain:
                self.trusted_origins = [f"https://{self.domain}"]
        if self.environment == "development":
            extra_hosts = [
                host.strip()
                for host in (self.ts_serve_host, self.lan_host, self.tunnel_host)
                if host and host.strip() and not host.strip().endswith(".invalid")
            ]
            if extra_hosts:
                self.allowed_hosts = _dedupe([*self.allowed_hosts, *extra_hosts])
                extra_origins = [f"https://{h}" for h in extra_hosts]
                if self.lan_host and not self.lan_host.strip().endswith(".invalid"):
                    extra_origins.append(f"http://{self.lan_host.strip()}")
                self.trusted_origins = _dedupe([*self.trusted_origins, *extra_origins])

    @property
    def data_dir(self) -> Path:
        """Root directory for runtime data files."""
        return self._data_dir if self._data_dir is not None else self.base_dir / "data"

    @property
    def logs_dir(self) -> Path:
        """Directory storing structured log files."""
        return self._logs_dir if self._logs_dir is not None else self.data_dir / "logs"

    @property
    def media_root(self) -> Path:
        """Directory storing user-uploaded media files."""
        return self._media_root if self._media_root is not None else self.data_dir / "mediafiles"

    @property
    def static_root(self) -> Path:
        """Directory storing collected static assets."""
        return self._static_root if self._static_root is not None else self.data_dir / "staticfiles"

    @property
    def postgres_dsn(self) -> str:
        """PostgreSQL connection URI."""
        user = quote(self.postgres_user, safe="")
        password = quote(self.postgres_password, safe="")
        return (
            f"postgresql://{user}:{password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def redis_url(self) -> str:
        """Valkey / Redis connection URI."""
        if self.redis_password:
            password = quote(self.redis_password, safe="")
            return f"redis://:{password}@{self.redis_host}:{self.redis_port}/{self.redis_db}"
        return f"redis://{self.redis_host}:{self.redis_port}/{self.redis_db}"

    @classmethod
    def from_env(
        cls,
        base_dir: Path | str | None = None,
        env_file: Path | str | None = None,
    ) -> Settings:
        """Construct ``Settings`` from ``.env``, ``.env.<environment>``, and ``os.environ``."""
        resolved_base = Path(base_dir) if base_dir is not None else Path(".")
        primary_env = Path(env_file) if env_file is not None else resolved_base / ".env"

        file_vars: dict[str, str] = {}
        if primary_env.is_file():
            file_vars.update(parse_env_content(primary_env.read_text(encoding="utf-8")))

        environment = (
            (os.environ.get("ENVIRONMENT") or file_vars.get("ENVIRONMENT") or "development")
            .strip()
            .lower()
        )

        env_specific = primary_env.parent / f".env.{environment}"
        if env_specific != primary_env and env_specific.is_file():
            file_vars.update(parse_env_content(env_specific.read_text(encoding="utf-8")))

        merged: dict[str, str] = {**file_vars, **os.environ}
        for key, file_path_raw in list(merged.items()):
            if not key.endswith("_FILE") or len(key) <= 5:
                continue
            base_key = key[:-5]
            existing_val = merged.get(base_key, "")
            if existing_val.strip() != "":
                continue
            secret_path = Path(file_path_raw.strip())
            if file_path_raw.strip() and secret_path.is_file():
                merged[base_key] = secret_path.read_text(encoding="utf-8").strip()

        def get_str(key: str, default: str) -> str:
            return merged.get(key, default)

        def get_int(key: str, default: int) -> int:
            raw = merged.get(key)
            cleaned = _parse_unquoted_value(raw) if raw is not None else ""
            return int(cleaned) if cleaned else default

        def get_bool(key: str, default: bool) -> bool:
            raw = merged.get(key)
            cleaned = _parse_unquoted_value(raw) if raw is not None else ""
            return _parse_bool(cleaned) if cleaned else default

        def get_path(key: str) -> Path | None:
            raw = merged.get(key, "").strip()
            return Path(raw) if raw else None

        debug = get_bool("DEBUG", environment == "development")

        allowed_hosts = _parse_csv(merged["ALLOWED_HOSTS"]) if "ALLOWED_HOSTS" in merged else []
        trusted_origins = (
            _parse_csv(merged["TRUSTED_ORIGINS"]) if "TRUSTED_ORIGINS" in merged else []
        )
        admin_ips_raw = (
            merged.get("ADMIN_ALLOWED_IPS")
            if "ADMIN_ALLOWED_IPS" in merged
            else merged.get("ADMIN_ALLOWED_CIDRS")
        )
        admin_allowed_ips = _parse_csv(admin_ips_raw) if admin_ips_raw is not None else []
        enabled_modules = (
            _parse_csv(merged["ENABLED_MODULES"])
            if "ENABLED_MODULES" in merged
            else list(_DEFAULT_ENABLED_MODULES)
        )

        postgres_port = get_int("POSTGRES_PORT", 5432)
        postgres_host_port = get_int("POSTGRES_HOST_PORT", postgres_port)
        redis_port = get_int("REDIS_PORT", 6379)
        redis_host_port = get_int("REDIS_HOST_PORT", redis_port)
        default_locale = get_str("DEFAULT_LOCALE", "en").strip() or "en"
        supported_locales = (
            _parse_csv(merged["SUPPORTED_LOCALES"])
            if "SUPPORTED_LOCALES" in merged
            else [default_locale]
        )

        version_file = resolved_base / "VERSION"
        file_app_version = (
            version_file.read_text(encoding="utf-8").strip() or "0.1.0"
            if version_file.is_file()
            else "0.1.0"
        )

        return cls(
            project_name=get_str("PROJECT_NAME", "crapload"),
            version=get_str("VERSION", VERSION),
            app_version=get_str("APP_VERSION", get_str("VERSION", file_app_version)).strip()
            or "0.1.0",
            environment=environment,
            debug=debug,
            domain=get_str("DOMAIN", "localhost"),
            secret_key=get_str("SECRET_KEY", "crapload-insecure-dev-key-change-me"),
            base_dir=resolved_base,
            multi_tenancy_enabled=get_bool("MULTI_TENANCY_ENABLED", True),
            server_host=get_str("SERVER_HOST", "127.0.0.1"),
            server_port=get_int("SERVER_PORT", 8000),
            bind_ip=get_str("BIND_IP", "127.0.0.1"),
            client_host=get_str("CLIENT_HOST", "127.0.0.1"),
            client_port=get_int("CLIENT_PORT", 5173),
            ssr_port=get_int("SSR_PORT", 4173),
            num_proxies=get_int("NUM_PROXIES", 1),
            postgres_host=get_str("POSTGRES_HOST", "127.0.0.1"),
            postgres_port=postgres_port,
            postgres_host_port=postgres_host_port,
            postgres_db=get_str("POSTGRES_DB", "crapload"),
            postgres_user=get_str("POSTGRES_USER", "crapload"),
            postgres_password=get_str("POSTGRES_PASSWORD", "crapload"),
            database_pool_min=get_int("DATABASE_POOL_MIN", 2),
            database_pool_max=get_int("DATABASE_POOL_MAX", 10),
            redis_host=get_str("REDIS_HOST", "127.0.0.1"),
            redis_port=redis_port,
            redis_host_port=redis_host_port,
            redis_db=get_int("REDIS_DB", 0),
            redis_password=get_str("REDIS_PASSWORD", ""),
            caddy_http_port=get_int("CADDY_HTTP_PORT", 80),
            caddy_https_port=get_int("CADDY_HTTPS_PORT", 443),
            log_level=get_str("LOG_LEVEL", "INFO").upper(),
            log_max_bytes=get_int("LOG_MAX_BYTES", 10 * 1024 * 1024),
            log_backup_count=get_int("LOG_BACKUP_COUNT", 7),
            allowed_hosts=allowed_hosts,
            trusted_origins=trusted_origins,
            admin_allowed_ips=admin_allowed_ips,
            ts_serve_host=get_str("TS_SERVE_HOST", "").strip(),
            lan_host=get_str("LAN_HOST", "").strip(),
            tunnel_host=get_str("TUNNEL_HOST", "").strip(),
            enabled_modules=enabled_modules,
            auth_allow_registration=get_bool("AUTH_ALLOW_REGISTRATION", False),
            auth_allow_password_reset=get_bool("AUTH_ALLOW_PASSWORD_RESET", False),
            auth_allow_magic_links=get_bool("AUTH_ALLOW_MAGIC_LINKS", False),
            session_ttl_seconds=get_int("SESSION_TTL_SECONDS", 60 * 60 * 24 * 7),
            passkey_rp_id=get_str("PASSKEY_RP_ID", ""),
            passkey_rp_name=get_str("PASSKEY_RP_NAME", ""),
            oauth_google_client_id=get_str("OAUTH_GOOGLE_CLIENT_ID", ""),
            oauth_google_client_secret=get_str("OAUTH_GOOGLE_CLIENT_SECRET", ""),
            oauth_github_client_id=get_str("OAUTH_GITHUB_CLIENT_ID", ""),
            oauth_github_client_secret=get_str("OAUTH_GITHUB_CLIENT_SECRET", ""),
            vapid_public_key=get_str("VAPID_PUBLIC_KEY", ""),
            vapid_private_key=get_str("VAPID_PRIVATE_KEY", ""),
            vapid_subject=get_str("VAPID_SUBJECT", ""),
            default_locale=default_locale,
            supported_locales=supported_locales,
            throttle_rates=_parse_throttle_rates(merged),
            openapi_enabled=get_bool("OPENAPI_ENABLED", False),
            metrics_token=get_str("METRICS_TOKEN", ""),
            ssr_url=get_str("SSR_URL", ""),
            ssr_enabled=get_bool("SSR_ENABLED", False),
            resend_api_key=get_str("RESEND_API_KEY", ""),
            default_from_email=get_str(
                "DEFAULT_FROM_EMAIL", get_str("EMAIL_FROM", "noreply@localhost")
            ),
            email_backend=get_str("EMAIL_BACKEND", "auto"),
            smtp_host=get_str("SMTP_HOST", ""),
            smtp_port=get_int("SMTP_PORT", 587),
            smtp_user=get_str("SMTP_USER", ""),
            smtp_password=get_str("SMTP_PASSWORD", ""),
            smtp_use_tls=get_bool("SMTP_USE_TLS", True),
            media_backend=get_str("MEDIA_BACKEND", "auto"),
            s3_endpoint=get_str("S3_ENDPOINT", ""),
            s3_bucket=get_str("S3_BUCKET", ""),
            s3_access_key=get_str("S3_ACCESS_KEY", ""),
            s3_secret_key=get_str("S3_SECRET_KEY", ""),
            s3_region=get_str("S3_REGION", "us-east-1"),
            stripe_api_key=get_str("STRIPE_API_KEY", get_str("STRIPE_SECRET_KEY", "")),
            stripe_webhook_secret=get_str("STRIPE_WEBHOOK_SECRET", ""),
            stripe_success_path=get_str("STRIPE_SUCCESS_PATH", "/api/billing/success"),
            stripe_cancel_path=get_str("STRIPE_CANCEL_PATH", "/billing/cancel"),
            ai_provider=get_str("AI_PROVIDER", "gemini").strip().lower() or "gemini",
            ai_model=get_str("AI_MODEL", "").strip(),
            openai_api_key=get_str("OPENAI_API_KEY", ""),
            anthropic_api_key=get_str("ANTHROPIC_API_KEY", ""),
            gemini_api_key=get_str("GEMINI_API_KEY", ""),
            ollama_base_url=get_str("OLLAMA_BASE_URL", "http://127.0.0.1:11434"),
            field_encryption_key=get_str("FIELD_ENCRYPTION_KEY", ""),
            cors_allowed_origins=(
                _parse_csv(merged["CORS_ALLOWED_ORIGINS"])
                if "CORS_ALLOWED_ORIGINS" in merged
                else []
            ),
            cors_allow_credentials=get_bool("CORS_ALLOW_CREDENTIALS", True),
            auth_max_failed_logins=get_int("AUTH_MAX_FAILED_LOGINS", 5),
            auth_lockout_seconds=get_int("AUTH_LOCKOUT_SECONDS", 900),
            maintenance_mode=get_bool("MAINTENANCE_MODE", False),
            max_request_body_bytes=get_int("MAX_REQUEST_BODY_BYTES", 10 * 1024 * 1024),
            strict_n1_check=get_bool("STRICT_N1_CHECK", False),
            alert_webhook_url=get_str("ALERT_WEBHOOK_URL", ""),
            alert_slack_webhook_url=get_str("ALERT_SLACK_WEBHOOK_URL", ""),
            alert_discord_webhook_url=get_str("ALERT_DISCORD_WEBHOOK_URL", ""),
            alert_telegram_bot_token=get_str("ALERT_TELEGRAM_BOT_TOKEN", ""),
            alert_telegram_chat_id=get_str("ALERT_TELEGRAM_CHAT_ID", ""),
            admin_enabled=get_bool("ADMIN_ENABLED", True),
            deploy_target=get_str("DEPLOY_TARGET", "swarm").strip().lower() or "swarm",
            stack_name=get_str("STACK_NAME", "crapload").strip() or "crapload",
            server_replicas=get_int("SERVER_REPLICAS", 1),
            worker_replicas=get_int("WORKER_REPLICAS", 1),
            ssr_replicas=get_int("SSR_REPLICAS", 1),
            uvicorn_workers=get_int("UVICORN_WORKERS", 1),
            registry_host=get_str("REGISTRY_HOST", "127.0.0.1").strip() or "127.0.0.1",
            registry_port=get_int("REGISTRY_PORT", 5000),
            swarm_agent_url=get_str("SWARM_AGENT_URL", "").strip(),
            swarm_agent_token=get_str("SWARM_AGENT_TOKEN", "").strip(),
            _data_dir=get_path("DATA_DIR"),
            _logs_dir=get_path("LOGS_DIR"),
            _media_root=get_path("MEDIA_ROOT"),
            _static_root=get_path("STATIC_ROOT"),
        )

    def validate(self) -> None:
        """Fail fast on invalid environment or insecure staging/production settings."""
        if self.environment not in _VALID_ENVIRONMENTS:
            valid = ", ".join(sorted(_VALID_ENVIRONMENTS))
            raise ConfigError(f"Invalid ENVIRONMENT {self.environment!r}; expected one of: {valid}")

        if self.environment in {"staging", "production"}:
            key = self.secret_key.strip()
            if key.lower() in _INSECURE_SECRET_KEYS or len(key) < 32:
                raise ConfigError(
                    "SECRET_KEY must be at least 32 characters and non-default "
                    f"in {self.environment}"
                )

        if self.environment == "production":
            domain = self.domain.strip().lower()
            if not domain or domain == "localhost":
                raise ConfigError(
                    "DOMAIN must be a non-empty public/private host (not 'localhost') in production"
                )
