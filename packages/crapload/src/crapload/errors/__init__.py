"""Self-hosted error inbox models, stack fingerprinting, and browser intake endpoint."""

from crapload.errors.capture import ErrorInbox, compute_fingerprint
from crapload.errors.models import ErrorEvent, ErrorGroup
from crapload.errors.views import (
    MAX_BROWSER_ERROR_BYTES,
    BrowserErrorIntakeView,
    BrowserErrorThrottle,
)

__all__ = [
    "BrowserErrorIntakeView",
    "BrowserErrorThrottle",
    "ErrorEvent",
    "ErrorGroup",
    "ErrorInbox",
    "MAX_BROWSER_ERROR_BYTES",
    "compute_fingerprint",
]
