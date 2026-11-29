"""Per-app /admin ModelAdmin registrations for the starter application."""

from __future__ import annotations

from starter.server.models import Note, Project

from crapload.admin import ModelAdmin, admin_site


@admin_site.register(Project)
class ProjectAdmin(ModelAdmin):
    """Admin configuration for Projects including SoftDelete Trash Bin."""

    list_display = ("id", "name", "slug", "status", "owner_id", "created_at")
    search_fields = ("name", "slug", "summary")
    list_filter = ("status",)


@admin_site.register(Note)
class NoteAdmin(ModelAdmin):
    """Admin configuration for Notes."""

    list_display = ("id", "title", "project_id", "pinned", "author_id", "created_at")
    search_fields = ("title", "body")
    list_filter = ("pinned",)
