"""Crapload framework package."""

from __future__ import annotations

from crapload.cbv import ActionView, APIView, ResourceView
from crapload.config import Settings
from crapload.http import CraploadApp, Router, include, path
from crapload.inertia import BunSSRClient, HeadMeta, PageView
from crapload.live import (
    LiveActor,
    LiveRegistry,
    LiveView,
    compute_html_diff,
    compute_json_patch,
    escape_html,
    safe_html,
)
from crapload.logging import get_logger, setup_logging
from crapload.modules import Module, ModuleRegistry
from crapload.orm import BaseModel, Field, ForeignKey, Model, Q, QuerySet
from crapload.rbac import Group, Permission, User
from crapload.signals import Signal
from crapload.utils.ulid import generate_ulid
from crapload.version import VERSION
from crapload.wire import RPCDispatcher, generate_backend_ts, invalidate_tags
from crapload.ws import ChannelHub, PresenceTracker, WebSocket, WebSocketDisconnect

__version__ = VERSION

__all__ = [
    "APIView",
    "ActionView",
    "BaseModel",
    "BunSSRClient",
    "ChannelHub",
    "CraploadApp",
    "Field",
    "ForeignKey",
    "Group",
    "HeadMeta",
    "LiveActor",
    "LiveRegistry",
    "LiveView",
    "Model",
    "Module",
    "ModuleRegistry",
    "PageView",
    "Permission",
    "PresenceTracker",
    "Q",
    "QuerySet",
    "RPCDispatcher",
    "ResourceView",
    "Router",
    "Settings",
    "Signal",
    "User",
    "VERSION",
    "WebSocket",
    "WebSocketDisconnect",
    "__version__",
    "compute_html_diff",
    "compute_json_patch",
    "escape_html",
    "generate_backend_ts",
    "generate_ulid",
    "get_logger",
    "include",
    "invalidate_tags",
    "path",
    "safe_html",
    "setup_logging",
]
