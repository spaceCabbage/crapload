"""SSRF-safe outbound alert dispatchers (Slack, Discord, Telegram, signed webhooks)."""

from crapload.alerts.notifiers import (
    AlertDispatcher,
    OutboundURLError,
    sign_webhook_payload,
    validate_outbound_url,
)

__all__ = [
    "AlertDispatcher",
    "OutboundURLError",
    "sign_webhook_payload",
    "validate_outbound_url",
]
