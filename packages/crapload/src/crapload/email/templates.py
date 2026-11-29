"""Styled, XSS-escaped responsive transactional email templates."""

from __future__ import annotations

from html import escape as escape_html
from typing import Any

_TEMPLATES: dict[str, dict[str, str]] = {
    "welcome": {
        "subject": "Welcome to {app_name}",
        "headline": "Welcome aboard, {name}",
        "intro": "Your {app_name} account is active and ready to build.",
        "cta_label": "Open Dashboard",
    },
    "verify_email": {
        "subject": "Verify your {app_name} email address",
        "headline": "Confirm your email address",
        "intro": "Click the button below to verify your email address for {app_name}.",
        "cta_label": "Verify Email",
    },
    "password_reset": {
        "subject": "Reset your {app_name} password",
        "headline": "Password reset requested",
        "intro": "Use the link below to choose a new password. If you did not request this, safely ignore this email.",
        "cta_label": "Reset Password",
    },
    "magic_link": {
        "subject": "Your {app_name} sign-in link",
        "headline": "Sign in with one click",
        "intro": "This sign-in link expires shortly and can only be used once.",
        "cta_label": "Sign In to {app_name}",
    },
    "workspace_invite": {
        "subject": "You are invited to join {workspace_name} on {app_name}",
        "headline": "Team invitation: {workspace_name}",
        "intro": "{inviter} invited you to collaborate inside {workspace_name}.",
        "cta_label": "Accept Invitation",
    },
    "invoice_receipt": {
        "subject": "{app_name} payment receipt — {amount}",
        "headline": "Payment received ({amount})",
        "intro": "Thank you for subscribing to {plan_name} on {app_name}.",
        "cta_label": "View Billing",
    },
}


class _SafeDict(dict[str, str]):
    def __missing__(self, key: str) -> str:
        return ""


def render_email_template(
    template_name: str,
    context: dict[str, Any] | None = None,
    *,
    app_name: str = "Crapload",
) -> tuple[str, str, str]:
    """Render ``(subject, text_body, html_body)`` with HTML escaping on all fields."""
    key = template_name.strip().lower()
    tpl = _TEMPLATES.get(key)
    if tpl is None:
        valid = ", ".join(sorted(_TEMPLATES))
        raise ValueError(f"Unknown email template {template_name!r}; expected one of: {valid}")

    raw_ctx = dict(context or {})
    raw_ctx.setdefault("app_name", app_name)
    raw_ctx.setdefault("name", "there")
    raw_ctx.setdefault("workspace_name", "Workspace")
    raw_ctx.setdefault("inviter", "A teammate")
    raw_ctx.setdefault("plan_name", "Pro")
    raw_ctx.setdefault("amount", "$0.00")
    raw_ctx.setdefault("action_url", str(raw_ctx.get("url") or "#"))

    plain_map = _SafeDict({k: str(v) for k, v in raw_ctx.items()})
    html_map = _SafeDict({k: escape_html(str(v)) for k, v in raw_ctx.items()})

    subject = tpl["subject"].format_map(plain_map).strip()
    headline = tpl["headline"].format_map(plain_map).strip()
    intro = tpl["intro"].format_map(plain_map).strip()
    cta_label = tpl["cta_label"].format_map(plain_map).strip()
    action_url = str(raw_ctx.get("action_url") or "")

    text_lines = [headline, "", intro]
    if action_url and action_url != "#":
        text_lines.extend(["", f"{cta_label}: {action_url}"])
    text_body = "\n".join(text_lines) + "\n"

    cta_html = ""
    if action_url and action_url != "#":
        safe_url = html_map["action_url"]
        cta_html = (
            f'<p style="margin:24px 0 0;"><a href="{safe_url}" '
            'style="display:inline-block;background:#4f46e5;color:#ffffff;'
            'text-decoration:none;font-weight:600;padding:12px 20px;border-radius:10px;">'
            f"{escape_html(cta_label)}</a></p>"
        )

    html_body = (
        "<!doctype html><html><body "
        'style="margin:0;padding:24px;background:#f8fafc;color:#0f172a;'
        'font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;">'
        '<div style="max-width:560px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;'
        'border-radius:16px;padding:28px;">'
        f'<div style="font-size:12px;font-weight:700;letter-spacing:0.06em;text-transform:uppercase;color:#6366f1;">{html_map["app_name"]}</div>'
        f'<h1 style="margin:10px 0 12px;font-size:22px;line-height:1.3;">{escape_html(headline)}</h1>'
        f'<p style="margin:0;font-size:15px;line-height:1.6;color:#334155;">{escape_html(intro)}</p>'
        f"{cta_html}"
        '<hr style="border:none;border-top:1px solid #e2e8f0;margin:28px 0 14px;" />'
        f'<p style="margin:0;font-size:12px;color:#64748b;">Sent securely by {html_map["app_name"]}.</p>'
        "</div></body></html>"
    )
    return subject, text_body, html_body


__all__ = ["render_email_template"]
