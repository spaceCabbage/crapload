"""Crapload framework package."""

from __future__ import annotations

from crapload.cbv import ActionView, APIView, ResourceView
from crapload.config import Settings
from crapload.http import CraploadApp, Router, include, path
from crapload.logging import get_logger, setup_logging
from crapload.modules import Module, ModuleRegistry
from crapload.orm import BaseModel, Field, ForeignKey, Model, Q, QuerySet
from crapload.rbac import Group, Permission, User
from crapload.signals import Signal
from crapload.utils.ulid import generate_ulid
from crapload.version import VERSION

__version__ = VERSION

__all__ = [
    "APIView",
    "ActionView",
    "BaseModel",
    "CraploadApp",
    "Field",
    "ForeignKey",
    "Group",
    "Model",
    "Module",
    "ModuleRegistry",
    "Permission",
    "Q",
    "QuerySet",
    "ResourceView",
    "Router",
    "Settings",
    "Signal",
    "User",
    "VERSION",
    "__version__",
    "generate_ulid",
    "get_logger",
    "include",
    "path",
    "setup_logging",
]
