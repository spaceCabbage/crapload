"""Class-Based Views, Schema validation, Permissions, and Rate Throttling."""

from __future__ import annotations

from crapload.cbv.export import BulkExportImportMixin
from crapload.cbv.openapi import generate_openapi_spec, render_openapi_docs_html
from crapload.cbv.permissions import (
    AllowAny,
    BasePermission,
    HasGroup,
    HasPermission,
    IsAuthenticated,
    IsReadOnly,
    IsStaff,
    IsSuperuser,
    check_permissions,
)
from crapload.cbv.schema import EmailStr, Schema, serialize_model
from crapload.cbv.throttling import (
    AnonRateThrottle,
    InMemoryThrottleStore,
    LoginRateThrottle,
    PasswordResetRateThrottle,
    RegisterRateThrottle,
    ScopedRateThrottle,
    UserRateThrottle,
    parse_rate,
)
from crapload.cbv.views import (
    ActionView,
    APIView,
    GenericAPIView,
    ListCreateView,
    ResourceView,
    RetrieveUpdateDestroyView,
    decode_cursor,
    encode_cursor,
)

__all__ = [
    "APIView",
    "ActionView",
    "AllowAny",
    "AnonRateThrottle",
    "BasePermission",
    "BulkExportImportMixin",
    "EmailStr",
    "GenericAPIView",
    "HasGroup",
    "HasPermission",
    "InMemoryThrottleStore",
    "IsAuthenticated",
    "IsReadOnly",
    "IsStaff",
    "IsSuperuser",
    "ListCreateView",
    "LoginRateThrottle",
    "PasswordResetRateThrottle",
    "RegisterRateThrottle",
    "ResourceView",
    "RetrieveUpdateDestroyView",
    "Schema",
    "ScopedRateThrottle",
    "UserRateThrottle",
    "check_permissions",
    "decode_cursor",
    "encode_cursor",
    "generate_openapi_spec",
    "parse_rate",
    "render_openapi_docs_html",
    "serialize_model",
]
