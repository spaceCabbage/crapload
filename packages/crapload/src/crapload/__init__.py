"""Crapload framework package."""

from __future__ import annotations

from crapload.config import Settings
from crapload.logging import get_logger, setup_logging
from crapload.modules import Module, ModuleRegistry
from crapload.signals import Signal
from crapload.utils.ulid import generate_ulid
from crapload.version import VERSION

__version__ = VERSION

__all__ = [
    "Module",
    "ModuleRegistry",
    "Settings",
    "Signal",
    "VERSION",
    "__version__",
    "generate_ulid",
    "get_logger",
    "setup_logging",
]
