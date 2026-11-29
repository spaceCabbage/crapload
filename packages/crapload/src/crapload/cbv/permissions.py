"""Composable DRF-style permission classes with &, |, ~ operators."""

from __future__ import annotations

import inspect
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from crapload.http.exceptions import ForbiddenError, UnauthorizedError

if TYPE_CHECKING:
    from crapload.http.request import Request

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _instantiate(perm: BasePermission | type[BasePermission]) -> BasePermission:
    return perm() if isinstance(perm, type) else perm


async def _eval_perm(result: Any) -> bool:
    if inspect.isawaitable(result):
        result = await result
    return bool(result)


class _PermissionMeta(type):
    """Allow composing permission classes directly with ``&``, ``|``, and ``~``."""

    def __and__(cls, other: BasePermission | type[BasePermission]) -> BasePermission:
        return _AndPermission(_instantiate(cls), _instantiate(other))

    def __or__(cls, other: BasePermission | type[BasePermission]) -> BasePermission:
        return _OrPermission(_instantiate(cls), _instantiate(other))

    def __invert__(cls) -> BasePermission:
        return _NotPermission(_instantiate(cls))


class BasePermission(metaclass=_PermissionMeta):
    """Base class for composable view and object permissions."""

    def has_permission(self, request: Request, view: Any) -> Any:
        return True

    def has_object_permission(self, request: Request, view: Any, obj: Any) -> Any:
        return True

    def __and__(self, other: BasePermission | type[BasePermission]) -> BasePermission:
        return _AndPermission(self, _instantiate(other))

    def __rand__(self, other: BasePermission | type[BasePermission]) -> BasePermission:
        return _AndPermission(_instantiate(other), self)

    def __or__(self, other: BasePermission | type[BasePermission]) -> BasePermission:
        return _OrPermission(self, _instantiate(other))

    def __ror__(self, other: BasePermission | type[BasePermission]) -> BasePermission:
        return _OrPermission(_instantiate(other), self)

    def __invert__(self) -> BasePermission:
        return _NotPermission(self)


class _AndPermission(BasePermission):
    def __init__(self, left: BasePermission, right: BasePermission) -> None:
        self.left = left
        self.right = right

    async def has_permission(self, request: Request, view: Any) -> bool:
        return (
            await _eval_perm(self.left.has_permission(request, view))
            and await _eval_perm(self.right.has_permission(request, view))
        )

    async def has_object_permission(self, request: Request, view: Any, obj: Any) -> bool:
        return (
            await _eval_perm(self.left.has_object_permission(request, view, obj))
            and await _eval_perm(self.right.has_object_permission(request, view, obj))
        )


class _OrPermission(BasePermission):
    def __init__(self, left: BasePermission, right: BasePermission) -> None:
        self.left = left
        self.right = right

    async def has_permission(self, request: Request, view: Any) -> bool:
        return (
            await _eval_perm(self.left.has_permission(request, view))
            or await _eval_perm(self.right.has_permission(request, view))
        )

    async def has_object_permission(self, request: Request, view: Any, obj: Any) -> bool:
        return (
            await _eval_perm(self.left.has_object_permission(request, view, obj))
            or await _eval_perm(self.right.has_object_permission(request, view, obj))
        )


class _NotPermission(BasePermission):
    def __init__(self, inner: BasePermission) -> None:
        self.inner = inner

    async def has_permission(self, request: Request, view: Any) -> bool:
        return not await _eval_perm(self.inner.has_permission(request, view))

    async def has_object_permission(self, request: Request, view: Any, obj: Any) -> bool:
        return not await _eval_perm(self.inner.has_object_permission(request, view, obj))


class AllowAny(BasePermission):
    """Unconditionally allow all requests."""

    def has_permission(self, request: Request, view: Any) -> bool:
        return True


class IsAuthenticated(BasePermission):
    """Allow only requests with an active authenticated ``request.user``."""

    def has_permission(self, request: Request, view: Any) -> bool:
        return request.user is not None and bool(getattr(request.user, "is_active", True))


class IsStaff(BasePermission):
    """Allow only authenticated active staff users."""

    def has_permission(self, request: Request, view: Any) -> bool:
        user = request.user
        return (
            user is not None
            and bool(getattr(user, "is_active", True))
            and bool(getattr(user, "is_staff", False))
        )


class IsSuperuser(BasePermission):
    """Allow only authenticated active superusers."""

    def has_permission(self, request: Request, view: Any) -> bool:
        user = request.user
        return (
            user is not None
            and bool(getattr(user, "is_active", True))
            and bool(getattr(user, "is_superuser", False))
        )


class IsReadOnly(BasePermission):
    """Allow only safe read-only HTTP methods (GET, HEAD, OPTIONS)."""

    def has_permission(self, request: Request, view: Any) -> bool:
        return request.method in _SAFE_METHODS


class HasPermission(BasePermission):
    """Allow authenticated users holding the RBAC permission ``codename``."""

    def __init__(self, codename: str) -> None:
        self.codename = codename

    async def has_permission(self, request: Request, view: Any) -> bool:
        user = request.user
        if user is None or not bool(getattr(user, "is_active", True)):
            return False
        checker = getattr(user, "has_perm", None)
        if not callable(checker):
            return False
        return await _eval_perm(checker(self.codename))


class HasGroup(BasePermission):
    """Allow authenticated users belonging to RBAC group ``name``."""

    def __init__(self, name: str) -> None:
        self.name = name

    async def has_permission(self, request: Request, view: Any) -> bool:
        user = request.user
        if user is None or not bool(getattr(user, "is_active", True)):
            return False
        checker = getattr(user, "has_group", None)
        if not callable(checker):
            return False
        return await _eval_perm(checker(self.name))


async def check_permissions(
    permissions: Sequence[BasePermission | type[BasePermission]],
    request: Request,
    view: Any,
    obj: Any = None,
) -> None:
    """Evaluate permission classes/instances and raise 401 or 403 on denial."""
    for entry in permissions:
        perm = _instantiate(entry)
        if obj is None:
            allowed = await _eval_perm(perm.has_permission(request, view))
        else:
            allowed = await _eval_perm(perm.has_object_permission(request, view, obj))
        if not allowed:
            if request.user is None:
                raise UnauthorizedError("Authentication required")
            raise ForbiddenError("Permission denied")


__all__ = [
    "AllowAny",
    "BasePermission",
    "HasGroup",
    "HasPermission",
    "IsAuthenticated",
    "IsReadOnly",
    "IsStaff",
    "IsSuperuser",
    "check_permissions",
]
