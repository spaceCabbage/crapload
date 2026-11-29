"""RBAC ORM models: User, Group, Permission, and join tables."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from crapload.orm import BaseModel, EmailField, Field, ForeignKey
from crapload.utils.crypto import hash_password, verify_password

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool


class Permission(BaseModel):
    """Named capability codename (e.g. ``users.edit``)."""

    codename: str = Field(unique=True, max_length=100)
    name: str = Field(max_length=150)
    description: str = Field(default="")


class Group(BaseModel):
    """Role or group aggregating multiple permissions."""

    name: str = Field(unique=True, max_length=100)
    description: str = Field(default="")


class User(BaseModel):
    """Core authenticated user model with scrypt passwords and cached RBAC lookups."""

    email: str = EmailField(unique=True)
    first_name: str = Field(max_length=50, default="")
    last_name: str = Field(max_length=50, default="")
    password_hash: str = Field(max_length=255, default="")
    is_active: bool = Field(default=True)
    is_staff: bool = Field(default=False)
    is_superuser: bool = Field(default=False)
    last_login: datetime | None = Field(nullable=True, default=None)
    email_verified_at: datetime | None = Field(nullable=True, default=None)

    def set_password(self, raw: str) -> None:
        """Hash and store ``raw`` password using scrypt."""
        self.password_hash = hash_password(raw)

    def check_password(self, raw: str) -> bool:
        """Verify ``raw`` password against stored ``password_hash``."""
        if not self.password_hash:
            return False
        return verify_password(raw, self.password_hash)

    @property
    def full_name(self) -> str:
        """Return trimmed ``first_name last_name``."""
        return f"{self.first_name or ''} {self.last_name or ''}".strip()

    def has_perm(self, codename: str) -> bool:
        """Return True if active user is superuser or has ``codename`` in ``_perm_cache``."""
        if not self.is_active:
            return False
        if self.is_superuser:
            return True
        cache: set[str] | None = getattr(self, "_perm_cache", None)
        if cache is None:
            return False
        return codename in cache

    def has_group(self, name: str) -> bool:
        """Return True if active user belongs to group ``name`` in ``_group_cache``."""
        if not self.is_active:
            return False
        cache: set[str] | None = getattr(self, "_group_cache", None)
        if cache is None:
            return False
        return name in cache

    async def load_groups(self, db: DatabasePool | None = None) -> set[str]:
        """Load group names for this user from the database and populate ``_group_cache``."""
        if not self.pk:
            self._group_cache: set[str] = set()
            return self._group_cache
        memberships = (
            await UserGroup.objects.filter(user=self.pk).select_related("group").all(db=db)
        )
        groups = {m.group.name for m in memberships if m.group is not None}
        self._group_cache = groups
        return groups

    async def load_permissions(self, db: DatabasePool | None = None) -> set[str]:
        """Load direct and group permission codenames into ``_perm_cache``."""
        if not self.pk:
            self._perm_cache: set[str] = set()
            return self._perm_cache

        perms: set[str] = set()
        direct = (
            await UserPermission.objects.filter(user=self.pk)
            .select_related("permission")
            .all(db=db)
        )
        for up in direct:
            if up.permission is not None:
                perms.add(up.permission.codename)

        memberships = await UserGroup.objects.filter(user=self.pk).all(db=db)
        group_ids = [m.group_id for m in memberships if m.group_id is not None]
        if group_ids:
            grp_perms = (
                await GroupPermission.objects.filter(group__in=group_ids)
                .select_related("permission")
                .all(db=db)
            )
            for gp in grp_perms:
                if gp.permission is not None:
                    perms.add(gp.permission.codename)

        self._perm_cache = perms
        return perms


class UserGroup(BaseModel):
    """Join model associating a ``User`` with a ``Group``."""

    user: User = ForeignKey(User, on_delete="CASCADE")
    group: Group = ForeignKey(Group, on_delete="CASCADE")


class GroupPermission(BaseModel):
    """Join model associating a ``Group`` with a ``Permission``."""

    group: Group = ForeignKey(Group, on_delete="CASCADE")
    permission: Permission = ForeignKey(Permission, on_delete="CASCADE")


class UserPermission(BaseModel):
    """Join model assigning a ``Permission`` directly to a ``User``."""

    user: User = ForeignKey(User, on_delete="CASCADE")
    permission: Permission = ForeignKey(Permission, on_delete="CASCADE")


__all__ = [
    "Group",
    "GroupPermission",
    "Permission",
    "User",
    "UserGroup",
    "UserPermission",
]
