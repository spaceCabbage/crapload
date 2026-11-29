"""Starter domain service functions keeping views thin and cohesive."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from starter.server.models import Note, Project

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool


async def create_project(
    *,
    owner_id: str | None,
    data: dict[str, Any],
    db: DatabasePool | None = None,
) -> Project:
    """Persist a new Project owned by ``owner_id``."""
    return await Project.objects.create(db=db, **data, owner_id=owner_id)


async def archive_project(
    project: Project,
    *,
    db: DatabasePool | None = None,
) -> Project:
    """Mark ``project`` as archived via explicit service mutation."""
    project.status = "archived"
    await project.save(db=db, force_update=True)
    return project


async def create_note(
    *,
    author_id: str | None,
    data: dict[str, Any],
    db: DatabasePool | None = None,
) -> Note:
    """Persist a new Note authored by ``author_id``."""
    return await Note.objects.create(db=db, **data, author_id=author_id)


__all__ = ["archive_project", "create_note", "create_project"]
