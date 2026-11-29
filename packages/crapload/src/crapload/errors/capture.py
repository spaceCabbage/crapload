"""Error fingerprinting, ErrorInbox grouping/capture, metrics, and optional alerting."""

from __future__ import annotations

import re
import traceback
from typing import TYPE_CHECKING, Any

from crapload.auth.sessions import _resolve_default_db_or_none
from crapload.errors.models import ErrorEvent, ErrorGroup
from crapload.http.metrics import MetricsRegistry, default_registry
from crapload.logging import get_logger
from crapload.orm.fields import utc_now
from crapload.utils.crypto import sha256_hex

if TYPE_CHECKING:
    from crapload.alerts.notifiers import AlertDispatcher
    from crapload.db.pool import DatabasePool

_logger = get_logger("errors")

_HEX_ADDR_RE = re.compile(r"0x[0-9a-fA-F]+")


def compute_fingerprint(title: str, stack: str = "", source: str = "server") -> str:
    """Compute a stable SHA-256 fingerprint from source, error title, and normalized stack."""
    norm_title = " ".join(title.strip().split())[:300]
    norm_lines: list[str] = []
    for raw_line in stack.splitlines():
        cleaned = _HEX_ADDR_RE.sub("0xADDR", raw_line.strip())
        if cleaned:
            norm_lines.append(cleaned)
    norm_stack = "\n".join(norm_lines[:20])
    material = f"{source.strip().lower()}|{norm_title}|{norm_stack}"
    return sha256_hex(material)


class ErrorInbox:
    """Self-hosted error tracker grouping occurrences by stack-trace fingerprint."""

    def __init__(
        self,
        *,
        db: DatabasePool | None = None,
        metrics: MetricsRegistry | None = None,
        alert_dispatcher: AlertDispatcher | None = None,
        alert_on_new: bool = True,
        alert_on_repeat: bool = False,
    ) -> None:
        self.db = db
        self.metrics = metrics or default_registry
        self.alert_dispatcher = alert_dispatcher
        self.alert_on_new = bool(alert_on_new)
        self.alert_on_repeat = bool(alert_on_repeat)

    async def capture_event(
        self,
        *,
        title: str,
        message: str = "",
        stack: str = "",
        source: str = "server",
        level: str = "error",
        url: str = "",
        user_id: str | None = None,
        context: dict[str, Any] | None = None,
        db: DatabasePool | None = None,
    ) -> tuple[ErrorGroup, ErrorEvent]:
        """Group and persist an error occurrence, update ``errors_total``, and optionally alert."""
        clean_source = source if source in {"server", "browser"} else "server"
        clean_title = (title or message or "Error").strip()[:300]
        clean_level = (
            level if level in {"debug", "info", "warning", "error", "critical"} else "error"
        )
        clean_url = (url or "")[:1000]
        fingerprint = compute_fingerprint(clean_title, stack, clean_source)
        now = utc_now()

        self.metrics.inc_counter(
            "errors_total",
            1.0,
            labels={"type": clean_source, "path": clean_url},
        )

        pool = _resolve_default_db_or_none(db if db is not None else self.db)
        if pool is None:
            group = ErrorGroup(
                fingerprint=fingerprint,
                title=clean_title,
                source=clean_source,
                level=clean_level,
                count=1,
                status="open",
                last_seen_at=now,
                sample_stack=stack[:10000],
            )
            event = ErrorEvent(
                group=group,
                message=message or clean_title,
                stack=stack[:10000],
                url=clean_url,
                user_id=user_id[:26] if user_id else None,
                context=dict(context or {}),
            )
            return group, event

        existing = await ErrorGroup.objects.filter(fingerprint=fingerprint).first(db=pool)
        is_new = existing is None
        if existing is None:
            group = await ErrorGroup.objects.create(
                db=pool,
                fingerprint=fingerprint,
                title=clean_title,
                source=clean_source,
                level=clean_level,
                count=1,
                status="open",
                last_seen_at=now,
                sample_stack=stack[:10000],
            )
        else:
            existing.count = int(existing.count or 0) + 1
            existing.last_seen_at = now
            if existing.status == "resolved":
                existing.status = "open"
            if not existing.sample_stack and stack:
                existing.sample_stack = stack[:10000]
            group = await existing.save(db=pool, force_update=True)

        event = await ErrorEvent.objects.create(
            db=pool,
            group=group,
            message=(message or clean_title)[:4000],
            stack=stack[:10000],
            url=clean_url,
            user_id=str(user_id)[:26] if user_id else None,
            context=dict(context or {}),
        )

        if self.alert_dispatcher is not None and (
            (is_new and self.alert_on_new) or (not is_new and self.alert_on_repeat)
        ):
            try:
                await self.alert_dispatcher.notify(
                    title=f"[{clean_source}] {clean_title}",
                    text=message or clean_title,
                    level=clean_level,
                    fields={
                        "fingerprint": fingerprint[:12],
                        "count": group.count,
                        "url": clean_url or "-",
                    },
                    metadata={"group_id": group.pk, "event_id": event.pk},
                )
            except Exception as exc:
                _logger.warning("ErrorInbox alert dispatch failed: %s", exc)

        return group, event

    async def capture_exception(
        self,
        exc: BaseException,
        *,
        url: str = "",
        user_id: str | None = None,
        context: dict[str, Any] | None = None,
        level: str = "error",
        db: DatabasePool | None = None,
    ) -> tuple[ErrorGroup, ErrorEvent]:
        """Extract exception type, message, and traceback and record via ``capture_event``."""
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        title = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
        return await self.capture_event(
            title=title,
            message=str(exc) or type(exc).__name__,
            stack=tb,
            source="server",
            level=level,
            url=url,
            user_id=user_id,
            context=context,
            db=db,
        )


__all__ = ["ErrorInbox", "compute_fingerprint"]
