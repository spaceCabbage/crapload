"""Pure-stdlib SSRF-safe outbound alerting for Slack, Discord, Telegram, and webhooks."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import ipaddress
import json
import socket
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse

from crapload.logging import get_logger

_logger = get_logger("alerts")

_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata",
        "metadata.google.internal",
        "ip6-localhost",
        "ip6-loopback",
    }
)
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal")

_LEVEL_COLORS: dict[str, int] = {
    "debug": 0x64748B,
    "info": 0x3B82F6,
    "warning": 0xF59E0B,
    "error": 0xEF4444,
    "critical": 0x991B1B,
}


class OutboundURLError(ValueError):
    """Raised when an outbound URL fails SSRF or scheme validation."""


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if (
        isinstance(ip_obj, ipaddress.IPv6Address)
        and ip_obj.ipv4_mapped is not None
        and _is_disallowed_ip(ip_obj.ipv4_mapped)
    ):
        return True
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    )


def validate_outbound_url(url: str, *, allow_private: bool = False) -> str:
    """Validate an outbound webhook/alert URL against SSRF and unsafe schemes."""
    if not isinstance(url, str) or not url:
        raise OutboundURLError("Outbound URL must be a non-empty string")
    if url != url.strip() or any(ord(ch) < 32 for ch in url):
        raise OutboundURLError("Outbound URL contains invalid whitespace or control characters")

    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise OutboundURLError(f"Unsupported URL scheme {parsed.scheme!r}; expected http or https")

    if not parsed.netloc or not parsed.hostname:
        raise OutboundURLError("Outbound URL must include a valid hostname")

    hostname = parsed.hostname.strip()
    lower_host = hostname.rstrip(".").lower()

    if allow_private:
        return url

    if lower_host in _BLOCKED_HOSTNAMES or any(lower_host.endswith(s) for s in _BLOCKED_SUFFIXES):
        raise OutboundURLError(f"Blocked private or metadata hostname: {hostname!r}")

    ip_candidate = lower_host.split("%", 1)[0]
    try:
        ip_obj = ipaddress.ip_address(ip_candidate)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if _is_disallowed_ip(ip_obj):
            raise OutboundURLError(f"Blocked non-public IP address: {hostname!r}")
        return url

    # Catch non-canonical IPv4 forms such as integer/hex/octal literals (e.g. 2130706433, 0x7f000001).
    try:
        packed = socket.inet_aton(ip_candidate)
    except OSError:
        packed = b""
    if packed:
        ipv4 = ipaddress.IPv4Address(packed)
        if _is_disallowed_ip(ipv4):
            raise OutboundURLError(f"Blocked non-public IPv4 literal: {hostname!r}")
        return url

    # Resolve DNS when available and reject any non-global address records.
    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        addr_info = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError:
        addr_info = []

    for entry in addr_info:
        sockaddr = entry[4]
        if not sockaddr:
            continue
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            continue
        if _is_disallowed_ip(resolved_ip):
            raise OutboundURLError(f"Hostname {hostname!r} resolved to blocked IP {raw_ip!r}")

    return url


def sign_webhook_payload(
    body: bytes,
    secret: str,
    *,
    timestamp: int | None = None,
) -> tuple[str, str]:
    """Compute ``(timestamp_str, sha256=<hex>)`` HMAC signature headers for a JSON webhook."""
    ts = str(int(time.time()) if timestamp is None else int(timestamp))
    signed_input = f"{ts}.".encode("ascii") + body
    digest = hmac.new(secret.encode("utf-8"), signed_input, hashlib.sha256).hexdigest()
    return ts, f"sha256={digest}"


class _SSRFRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler re-validating redirect target URLs against SSRF."""

    def __init__(self, *, allow_private: bool) -> None:
        self._allow_private = allow_private

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Mapping[str, str],
        newurl: str,
    ) -> urllib.request.Request | None:
        validate_outbound_url(newurl, allow_private=self._allow_private)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_ORIG_URLOPEN = urllib.request.urlopen


def _send_raw_webhook_sync(
    url: str,
    body: bytes,
    headers: Mapping[str, str] | None,
    timeout: float,
    allow_private: bool,
) -> dict[str, Any]:
    validated = validate_outbound_url(url, allow_private=allow_private)
    req_headers: dict[str, str] = {
        "Content-Type": "application/json; charset=utf-8",
        "Accept": "application/json",
        "User-Agent": "crapload-alerts/1.0",
    }
    if headers:
        req_headers.update({str(k): str(v) for k, v in headers.items()})

    req = urllib.request.Request(validated, data=body, headers=req_headers, method="POST")
    try:
        if urllib.request.urlopen is not _ORIG_URLOPEN:
            ctx = urllib.request.urlopen(req, timeout=timeout)
        else:
            opener = urllib.request.build_opener(_SSRFRedirectHandler(allow_private=allow_private))
            ctx = opener.open(req, timeout=timeout)
        with ctx as resp:
            status = getattr(resp, "status", 200)
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        raise RuntimeError(f"Alert endpoint returned HTTP {exc.code}: {err_body}") from exc

    parsed_body: Any = None
    if raw:
        try:
            parsed_body = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            parsed_body = raw.decode("utf-8", errors="replace")

    return {"status": int(status), "body": parsed_body}


def _send_http_json_sync(
    url: str,
    payload: Mapping[str, Any],
    *,
    headers: Mapping[str, str] | None = None,
    timeout: float = 10.0,
    allow_private: bool = False,
) -> dict[str, Any]:
    body = json.dumps(payload, separators=(",", ":"), default=str).encode("utf-8")
    return _send_raw_webhook_sync(url, body, headers, timeout, allow_private)


class AlertDispatcher:
    """Async outbound alert dispatcher for Slack, Discord, Telegram, and signed webhooks."""

    def __init__(
        self,
        *,
        timeout: float = 10.0,
        allow_private: bool = False,
        slack_url: str = "",
        discord_url: str = "",
        telegram_bot_token: str = "",
        telegram_chat_id: str = "",
        webhook_url: str = "",
        webhook_secret: str = "",
    ) -> None:
        self.timeout = float(timeout)
        self.allow_private = bool(allow_private)
        self.slack_url = slack_url
        self.discord_url = discord_url
        self.telegram_bot_token = telegram_bot_token
        self.telegram_chat_id = telegram_chat_id
        self.webhook_url = webhook_url
        self.webhook_secret = webhook_secret

    async def _post_json(
        self,
        url: str,
        payload: Mapping[str, Any],
        *,
        headers: Mapping[str, str] | None = None,
        allow_private: bool | None = None,
    ) -> dict[str, Any]:
        effective_allow_private = self.allow_private if allow_private is None else allow_private
        return await asyncio.to_thread(
            _send_http_json_sync,
            url,
            payload,
            headers=headers,
            timeout=self.timeout,
            allow_private=effective_allow_private,
        )

    async def send_slack(
        self,
        webhook_url: str,
        text: str,
        *,
        title: str = "",
        level: str = "error",
        fields: Mapping[str, Any] | None = None,
        allow_private: bool | None = None,
    ) -> dict[str, Any]:
        """Format and send an alert message to a Slack incoming webhook."""
        blocks: list[dict[str, Any]] = []
        if title:
            blocks.append(
                {
                    "type": "header",
                    "text": {"type": "plain_text", "text": f"[{level.upper()}] {title}"[:150]},
                }
            )
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": text[:3000]},
            }
        )
        if fields:
            slack_fields = [
                {"type": "mrkdwn", "text": f"*{k}*\n{v}"} for k, v in list(fields.items())[:10]
            ]
            blocks.append({"type": "section", "fields": slack_fields})

        summary = f"[{level.upper()}] {title}: {text}" if title else f"[{level.upper()}] {text}"
        return await self._post_json(
            webhook_url,
            {"text": summary, "blocks": blocks},
            allow_private=allow_private,
        )

    async def send_discord(
        self,
        webhook_url: str,
        text: str,
        *,
        title: str = "",
        level: str = "error",
        fields: Mapping[str, Any] | None = None,
        allow_private: bool | None = None,
    ) -> dict[str, Any]:
        """Format and send an alert embed to a Discord webhook."""
        color = _LEVEL_COLORS.get(level.lower(), _LEVEL_COLORS["error"])
        embed: dict[str, Any] = {
            "title": (title or f"{level.upper()} Alert")[:256],
            "description": text[:4096],
            "color": color,
        }
        if fields:
            embed["fields"] = [
                {"name": str(k)[:256], "value": str(v)[:1024], "inline": True}
                for k, v in list(fields.items())[:25]
            ]
        return await self._post_json(
            webhook_url,
            {"embeds": [embed]},
            allow_private=allow_private,
        )

    async def send_telegram(
        self,
        bot_token: str,
        chat_id: str,
        text: str,
        *,
        title: str = "",
        level: str = "error",
        parse_mode: str = "HTML",
        api_base: str = "https://api.telegram.org",
        allow_private: bool | None = None,
    ) -> dict[str, Any]:
        """Send an alert message via the Telegram Bot ``sendMessage`` API."""
        if not bot_token or not chat_id:
            raise ValueError("Telegram bot_token and chat_id are required")
        base = api_base.rstrip("/")
        url = f"{base}/bot{bot_token}/sendMessage"
        if parse_mode.upper() == "HTML":
            header = (
                f"<b>[{html.escape(level.upper())}] {html.escape(title)}</b>\n" if title else ""
            )
            formatted = f"{header}{html.escape(text)}"
        else:
            header = f"[{level.upper()}] {title}\n" if title else ""
            formatted = f"{header}{text}"

        return await self._post_json(
            url,
            {
                "chat_id": chat_id,
                "text": formatted[:4096],
                "parse_mode": parse_mode,
                "disable_web_page_preview": True,
            },
            allow_private=allow_private,
        )

    async def send_webhook(
        self,
        url: str,
        payload: Mapping[str, Any],
        *,
        secret: str = "",
        headers: Mapping[str, str] | None = None,
        allow_private: bool | None = None,
    ) -> dict[str, Any]:
        """Send a generic JSON webhook alert, optionally signed with HMAC-SHA256."""
        req_headers = dict(headers) if headers else {}
        if secret:
            body_bytes = json.dumps(payload, separators=(",", ":"), default=str).encode("utf-8")
            ts, sig = sign_webhook_payload(body_bytes, secret)
            req_headers["X-Crapload-Timestamp"] = ts
            req_headers["X-Crapload-Signature"] = sig
            effective_allow_private = self.allow_private if allow_private is None else allow_private
            return await asyncio.to_thread(
                _send_raw_webhook_sync,
                url,
                body_bytes,
                req_headers,
                self.timeout,
                effective_allow_private,
            )

        return await self._post_json(
            url,
            payload,
            headers=req_headers,
            allow_private=allow_private,
        )

    async def notify(
        self,
        *,
        title: str,
        text: str,
        level: str = "error",
        fields: Mapping[str, Any] | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Dispatch an alert to all configured channels on this dispatcher."""
        results: dict[str, Any] = {}
        if self.slack_url:
            results["slack"] = await self.send_slack(
                self.slack_url,
                text,
                title=title,
                level=level,
                fields=fields,
            )
        if self.discord_url:
            results["discord"] = await self.send_discord(
                self.discord_url,
                text,
                title=title,
                level=level,
                fields=fields,
            )
        if self.telegram_bot_token and self.telegram_chat_id:
            results["telegram"] = await self.send_telegram(
                self.telegram_bot_token,
                self.telegram_chat_id,
                text,
                title=title,
                level=level,
            )
        if self.webhook_url:
            payload = {
                "title": title,
                "text": text,
                "level": level,
                "fields": dict(fields) if fields else {},
                "metadata": dict(metadata) if metadata else {},
            }
            results["webhook"] = await self.send_webhook(
                self.webhook_url,
                payload,
                secret=self.webhook_secret,
            )
        return results


__all__ = [
    "AlertDispatcher",
    "OutboundURLError",
    "sign_webhook_payload",
    "validate_outbound_url",
]
