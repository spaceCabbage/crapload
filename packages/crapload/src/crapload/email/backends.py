"""Pure-stdlib email message, backends (Console, Mailbox, Resend, SMTP), and dispatcher."""

from __future__ import annotations

import asyncio
import json
import smtplib
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from email.message import EmailMessage as StdlibEmailMessage
from typing import TYPE_CHECKING, Any

from crapload.auth.sessions import _resolve_default_db_or_none
from crapload.config import Settings
from crapload.email.mailbox import (
    MemoryMailboxEntry,
    MemoryMailboxStore,
    StoredEmail,
    default_mailbox_store,
)
from crapload.jobs.queue import JobQueue, TaskRegistry, default_task_registry
from crapload.logging import get_logger
from crapload.orm.fields import utc_now

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.jobs.models import JobRecord

_logger = get_logger("email")

SEND_EMAIL_TASK_NAME = "crapload.email.send"


@dataclass(slots=True)
class EmailMessage:
    """Typed email message payload."""

    to: list[str]
    subject: str
    text_body: str = ""
    html_body: str = ""
    from_email: str = ""
    reply_to: str = ""
    headers: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if isinstance(self.to, str):
            self.to = [self.to]
        else:
            self.to = [str(addr).strip() for addr in self.to if str(addr).strip()]
        if self.headers is None:
            self.headers = {}

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EmailMessage:
        return cls(
            to=list(data.get("to") or []),
            subject=str(data.get("subject") or ""),
            text_body=str(data.get("text_body") or ""),
            html_body=str(data.get("html_body") or ""),
            from_email=str(data.get("from_email") or ""),
            reply_to=str(data.get("reply_to") or ""),
            headers={str(k): str(v) for k, v in (data.get("headers") or {}).items()},
        )


class BaseEmailBackend:
    """Abstract async email delivery backend."""

    default_from: str = "noreply@localhost"

    def _resolve_from(self, message: EmailMessage) -> str:
        return message.from_email.strip() or self.default_from

    async def send(self, message: EmailMessage) -> dict[str, Any]:
        """Deliver ``message`` and return provider delivery metadata."""
        raise NotImplementedError


class ConsoleEmailBackend(BaseEmailBackend):
    """Development backend writing rendered email details to structured logs/console."""

    def __init__(self, *, default_from: str = "noreply@localhost", stream: Any = None) -> None:
        self.default_from = default_from
        self.stream = stream

    async def send(self, message: EmailMessage) -> dict[str, Any]:
        sender = self._resolve_from(message)
        rendered = (
            f"--- EMAIL ---\n"
            f"From: {sender}\n"
            f"To: {', '.join(message.to)}\n"
            f"Subject: {message.subject}\n"
            f"{message.text_body or message.html_body}\n"
            f"-------------"
        )
        if self.stream is not None:
            self.stream.write(rendered + "\n")
        _logger.info(
            "Email rendered to console",
            extra={"to": message.to, "subject": message.subject, "from": sender},
        )
        return {"backend": "console", "to": list(message.to), "subject": message.subject}


class MailboxEmailBackend(BaseEmailBackend):
    """Development backend capturing emails into ``StoredEmail`` / ``MemoryMailboxStore``."""

    def __init__(
        self,
        *,
        db: DatabasePool | None = None,
        store: MemoryMailboxStore | None = None,
        default_from: str = "noreply@localhost",
    ) -> None:
        self.db = db
        self.store = store or default_mailbox_store
        self.default_from = default_from

    async def send(self, message: EmailMessage) -> dict[str, Any]:
        sender = self._resolve_from(message)
        now = utc_now()
        entry = MemoryMailboxEntry(
            to_addrs=list(message.to),
            from_email=sender,
            reply_to=message.reply_to,
            subject=message.subject,
            text_body=message.text_body,
            html_body=message.html_body,
            headers=dict(message.headers),
            backend="mailbox",
            sent_at=now,
        )
        self.store.append(entry)

        record_id = entry.id
        pool = _resolve_default_db_or_none(self.db)
        if pool is not None:
            try:
                stored = await StoredEmail.objects.create(
                    db=pool,
                    to_addrs=list(message.to),
                    from_email=sender,
                    reply_to=message.reply_to,
                    subject=message.subject,
                    text_body=message.text_body,
                    html_body=message.html_body,
                    headers=dict(message.headers),
                    backend="mailbox",
                    sent_at=now,
                )
                record_id = str(stored.pk)
            except Exception:
                pass

        return {"backend": "mailbox", "id": record_id, "to": list(message.to)}


def _resend_post_sync(
    api_url: str,
    api_key: str,
    payload: dict[str, Any],
    timeout: float,
) -> dict[str, Any]:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(
        api_url,
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "crapload-email/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = getattr(resp, "status", 200)
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        raise RuntimeError(f"Resend API error HTTP {exc.code}: {err_body}") from exc

    parsed = json.loads(raw.decode("utf-8")) if raw else {}
    return {"backend": "resend", "status": int(status), "response": parsed}


class ResendEmailBackend(BaseEmailBackend):
    """Production email backend calling Resend REST API via pure stdlib ``urllib.request``."""

    def __init__(
        self,
        api_key: str,
        *,
        default_from: str = "noreply@localhost",
        api_url: str = "https://api.resend.com/emails",
        timeout: float = 10.0,
    ) -> None:
        if not api_key:
            raise ValueError("ResendEmailBackend requires a non-empty api_key")
        self.api_key = api_key
        self.default_from = default_from
        self.api_url = api_url
        self.timeout = float(timeout)

    async def send(self, message: EmailMessage) -> dict[str, Any]:
        if not message.to:
            raise ValueError("EmailMessage.to must contain at least one recipient")
        payload: dict[str, Any] = {
            "from": self._resolve_from(message),
            "to": list(message.to),
            "subject": message.subject,
        }
        if message.text_body:
            payload["text"] = message.text_body
        if message.html_body:
            payload["html"] = message.html_body
        if message.reply_to:
            payload["reply_to"] = message.reply_to
        if message.headers:
            payload["headers"] = dict(message.headers)

        return await asyncio.to_thread(
            _resend_post_sync,
            self.api_url,
            self.api_key,
            payload,
            self.timeout,
        )


def _smtp_send_sync(
    *,
    host: str,
    port: int,
    username: str,
    password: str,
    use_tls: bool,
    use_ssl: bool,
    timeout: float,
    msg: StdlibEmailMessage,
) -> dict[str, Any]:
    if use_ssl:
        with smtplib.SMTP_SSL(host=host, port=port, timeout=timeout) as client:
            if username:
                client.login(username, password)
            client.send_message(msg)
    else:
        with smtplib.SMTP(host=host, port=port, timeout=timeout) as client:
            if use_tls:
                client.starttls()
            if username:
                client.login(username, password)
            client.send_message(msg)
    return {"backend": "smtp", "host": host, "port": port, "to": msg.get_all("To", [])}


class SMTPEmailBackend(BaseEmailBackend):
    """Standard-library ``smtplib.SMTP`` / ``SMTP_SSL`` async-dispatched email backend."""

    def __init__(
        self,
        *,
        host: str = "localhost",
        port: int = 587,
        username: str = "",
        password: str = "",
        use_tls: bool = True,
        use_ssl: bool = False,
        default_from: str = "noreply@localhost",
        timeout: float = 10.0,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.username = username
        self.password = password
        self.use_tls = bool(use_tls)
        self.use_ssl = bool(use_ssl)
        self.default_from = default_from
        self.timeout = float(timeout)

    def build_mime_message(self, message: EmailMessage) -> StdlibEmailMessage:
        """Convert ``EmailMessage`` into a standard-library ``email.message.EmailMessage``."""
        msg = StdlibEmailMessage()
        msg["Subject"] = message.subject
        msg["From"] = self._resolve_from(message)
        msg["To"] = ", ".join(message.to)
        if message.reply_to:
            msg["Reply-To"] = message.reply_to
        for name, value in message.headers.items():
            msg[name] = value

        if message.text_body and message.html_body:
            msg.set_content(message.text_body)
            msg.add_alternative(message.html_body, subtype="html")
        elif message.html_body:
            msg.set_content(message.html_body, subtype="html")
        else:
            msg.set_content(message.text_body or "")
        return msg

    async def send(self, message: EmailMessage) -> dict[str, Any]:
        if not message.to:
            raise ValueError("EmailMessage.to must contain at least one recipient")
        mime_msg = self.build_mime_message(message)
        return await asyncio.to_thread(
            _smtp_send_sync,
            host=self.host,
            port=self.port,
            username=self.username,
            password=self.password,
            use_tls=self.use_tls,
            use_ssl=self.use_ssl,
            timeout=self.timeout,
            msg=mime_msg,
        )


class SmartEmailBackend(BaseEmailBackend):
    """Auto-select Resend in production when configured, or dev Mailbox/Console."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        db: DatabasePool | None = None,
        store: MemoryMailboxStore | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self.db = db
        self.store = store or default_mailbox_store
        self.default_from = self.settings.default_from_email

    def resolve_backend(self) -> BaseEmailBackend:
        """Instantiate the appropriate concrete backend for the current settings."""
        mode = getattr(self.settings, "email_backend", "auto").strip().lower()
        if mode == "console":
            return ConsoleEmailBackend(default_from=self.settings.default_from_email)
        if mode == "mailbox":
            return MailboxEmailBackend(
                db=self.db,
                store=self.store,
                default_from=self.settings.default_from_email,
            )
        if mode == "resend" or (mode == "auto" and self.settings.resend_api_key):
            return ResendEmailBackend(
                self.settings.resend_api_key,
                default_from=self.settings.default_from_email,
            )
        smtp_host = getattr(self.settings, "smtp_host", "")
        if mode == "smtp" or (mode == "auto" and smtp_host):
            return SMTPEmailBackend(
                host=smtp_host or "localhost",
                port=getattr(self.settings, "smtp_port", 587),
                username=getattr(self.settings, "smtp_user", ""),
                password=getattr(self.settings, "smtp_password", ""),
                use_tls=getattr(self.settings, "smtp_use_tls", True),
                default_from=self.settings.default_from_email,
            )
        if self.settings.debug or self.settings.environment == "development":
            return MailboxEmailBackend(
                db=self.db,
                store=self.store,
                default_from=self.settings.default_from_email,
            )
        return ConsoleEmailBackend(default_from=self.settings.default_from_email)

    async def send(self, message: EmailMessage) -> dict[str, Any]:
        backend = self.resolve_backend()
        return await backend.send(message)


class AsyncEmailDispatcher:
    """Enqueues emails onto ``JobQueue`` when DB is attached, or sends directly otherwise."""

    def __init__(
        self,
        *,
        backend: BaseEmailBackend | None = None,
        settings: Settings | None = None,
        db: DatabasePool | None = None,
        job_queue: JobQueue | None = None,
        registry: TaskRegistry | None = None,
        queue_name: str = "email",
    ) -> None:
        self.settings = settings or Settings()
        self.db = db
        self.backend = backend or SmartEmailBackend(self.settings, db=db)
        self.registry = registry or default_task_registry
        self.job_queue = job_queue or JobQueue(registry=self.registry)
        self.queue_name = queue_name
        self._register_task()

    def _register_task(self) -> None:
        async def _send_email_task(**payload: Any) -> dict[str, Any]:
            msg = EmailMessage.from_dict(payload)
            return await self.backend.send(msg)

        self.registry.register(_send_email_task, name=SEND_EMAIL_TASK_NAME, queue=self.queue_name)

    async def send(
        self,
        message: EmailMessage,
        *,
        db: DatabasePool | None = None,
        force_direct: bool = False,
    ) -> dict[str, Any] | JobRecord:
        """Queue ``message`` via ``JobQueue`` if a DB pool is attached, else send immediately."""
        pool = db if db is not None else self.db
        if pool is not None and not force_direct:
            return await self.job_queue.enqueue(
                SEND_EMAIL_TASK_NAME,
                payload=message.to_dict(),
                queue=self.queue_name,
                db=pool,
            )
        return await self.backend.send(message)


__all__ = [
    "AsyncEmailDispatcher",
    "BaseEmailBackend",
    "ConsoleEmailBackend",
    "EmailMessage",
    "MailboxEmailBackend",
    "ResendEmailBackend",
    "SEND_EMAIL_TASK_NAME",
    "SMTPEmailBackend",
    "SmartEmailBackend",
]
