"""Starter domain models demonstrating SoftDeleteModel, ForeignKey, and FTS."""

from __future__ import annotations

from crapload.orm import Field, ForeignKey, SearchVectorField, SoftDeleteModel
from crapload.rbac import User


class Project(SoftDeleteModel):
    """Workspace project tracked with soft deletes and full-text search."""

    name: str = Field(max_length=160, index=True, python_type=str)
    slug: str = Field(max_length=120, unique=True, python_type=str)
    summary: str = Field(default="", max_length=500, python_type=str)
    status: str = Field(
        default="active",
        max_length=32,
        choices=("draft", "active", "archived"),
        index=True,
        python_type=str,
    )
    owner: User = ForeignKey(User, on_delete="CASCADE", related_name="projects")
    search_vector: str | None = SearchVectorField()

    class Meta:
        table_name = "starter_project"


class Note(SoftDeleteModel):
    """Project note with markdown body and soft-delete Trash Bin support."""

    project: Project = ForeignKey(Project, on_delete="CASCADE", related_name="notes")
    author: User = ForeignKey(User, on_delete="CASCADE", related_name="notes")
    title: str = Field(max_length=200, python_type=str)
    body: str = Field(default="", python_type=str)
    pinned: bool = Field(default=False, index=True, python_type=bool)

    class Meta:
        table_name = "starter_note"
