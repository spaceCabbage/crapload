"""Pure-stdlib email backends, async dispatcher, and debug-only /dev/mailbox UI."""

from crapload.email.backends import (
    SEND_EMAIL_TASK_NAME,
    AsyncEmailDispatcher,
    BaseEmailBackend,
    ConsoleEmailBackend,
    EmailMessage,
    MailboxEmailBackend,
    ResendEmailBackend,
    SmartEmailBackend,
    SMTPEmailBackend,
)
from crapload.email.mailbox import (
    MailboxDevView,
    MemoryMailboxEntry,
    MemoryMailboxStore,
    StoredEmail,
    default_mailbox_store,
)
from crapload.email.templates import render_email_template

__all__ = [
    "AsyncEmailDispatcher",
    "BaseEmailBackend",
    "ConsoleEmailBackend",
    "EmailMessage",
    "MailboxDevView",
    "MailboxEmailBackend",
    "MemoryMailboxEntry",
    "MemoryMailboxStore",
    "ResendEmailBackend",
    "SEND_EMAIL_TASK_NAME",
    "SMTPEmailBackend",
    "SmartEmailBackend",
    "StoredEmail",
    "default_mailbox_store",
    "render_email_template",
]
