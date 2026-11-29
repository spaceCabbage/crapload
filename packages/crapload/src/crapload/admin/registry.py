"""Admin model registry, ModelAdmin configuration, and AdminAction primitives."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from crapload.cbv.schema import serialize_model
from crapload.orm.models import Model, SoftDeleteModel

if TYPE_CHECKING:
    from crapload.orm.queryset import QuerySet

_CAMEL_RE_1 = re.compile(r"(.)([A-Z][a-z]+)")
_CAMEL_RE_2 = re.compile(r"([a-z0-9])([A-Z])")
_DEFAULT_EXCLUDED_FIELDS: tuple[str, ...] = ("password_hash", "token_hash", "csrf_secret")


def _camel_to_snake(name: str) -> str:
    s1 = _CAMEL_RE_1.sub(r"\1_\2", name)
    return _CAMEL_RE_2.sub(r"\1_\2", s1).lower()


def _default_slug(model: type[Model]) -> str:
    meta = getattr(model, "_meta", None)
    table_name = getattr(meta, "table_name", "") if meta is not None else ""
    if table_name:
        return str(table_name).strip().lower()
    return _camel_to_snake(model.__name__)


@dataclass(slots=True)
class AdminAction:
    """Declarative bulk action executable from the admin model console."""

    name: str
    label: str
    handler: Callable[..., Any]
    requires_confirmation: bool = False
    description: str = ""


class ModelAdmin:
    """Per-model configuration for the ``/admin`` Control Plane."""

    model: type[Model] | None = None
    list_display: Sequence[str] = ()
    search_fields: Sequence[str] = ()
    list_filter: Sequence[str] = ()
    ordering: Sequence[str] = ()
    readonly_fields: Sequence[str] = ()
    actions: Sequence[AdminAction] = ()
    can_delete: bool = True
    can_create: bool = True
    can_edit: bool = True
    supports_soft_delete: bool | None = None
    exclude_fields: Sequence[str] = _DEFAULT_EXCLUDED_FIELDS
    slug: str = ""
    label: str = ""
    per_page: int = 25

    def __init__(
        self,
        model: type[Model] | None = None,
        *,
        site: AdminSite | None = None,
        **options: Any,
    ) -> None:
        cls = type(self)
        resolved_model = model if model is not None else cls.model
        if resolved_model is None or not (
            isinstance(resolved_model, type) and issubclass(resolved_model, Model)
        ):
            raise ValueError("ModelAdmin requires a concrete ORM Model subclass")

        self.model: type[Model] = resolved_model
        self._site = site
        self._options = dict(options)

        self.list_display: list[str] = list(options.get("list_display", cls.list_display))
        self.search_fields: list[str] = list(options.get("search_fields", cls.search_fields))
        self.list_filter: list[str] = list(options.get("list_filter", cls.list_filter))
        self.ordering: list[str] = list(options.get("ordering", cls.ordering))
        self.readonly_fields: list[str] = list(options.get("readonly_fields", cls.readonly_fields))
        self.actions: list[AdminAction] = list(options.get("actions", cls.actions))
        self.can_delete: bool = bool(options.get("can_delete", cls.can_delete))
        self.can_create: bool = bool(options.get("can_create", cls.can_create))
        self.can_edit: bool = bool(options.get("can_edit", cls.can_edit))
        self.exclude_fields: tuple[str, ...] = tuple(
            options.get("exclude_fields", cls.exclude_fields)
        )
        self.per_page: int = max(1, int(options.get("per_page", cls.per_page)))

        if "supports_soft_delete" in options:
            self.supports_soft_delete = bool(options["supports_soft_delete"])
        elif cls.supports_soft_delete is not None:
            self.supports_soft_delete = bool(cls.supports_soft_delete)
        else:
            self.supports_soft_delete = issubclass(resolved_model, SoftDeleteModel)

        raw_slug = str(options.get("slug", cls.slug) or "").strip().lower()
        self.slug: str = raw_slug or _default_slug(resolved_model)
        self.label: str = str(options.get("label", cls.label) or resolved_model.__name__)

        if not self.list_display:
            excluded = set(self.exclude_fields)
            self.list_display = [
                fname for fname in resolved_model._meta.fields if fname not in excluded
            ][:8]

        if not self.ordering:
            if "created_at" in resolved_model._meta.fields:
                self.ordering = ["-created_at"]
            elif resolved_model._meta.pk_name:
                self.ordering = [f"-{resolved_model._meta.pk_name}"]

    def __call__(self, admin_cls: type[ModelAdmin]) -> type[ModelAdmin]:
        """Support ``@admin_site.register(Model, ...)`` decoration on a ``ModelAdmin`` subclass."""
        if not (isinstance(admin_cls, type) and issubclass(admin_cls, ModelAdmin)):
            raise TypeError("@admin_site.register(Model, ...) must decorate a ModelAdmin subclass")
        if self._site is not None:
            self._site.register(self.model, admin_cls, **self._options)
        return admin_cls

    def get_queryset(
        self,
        *,
        include_deleted: bool = False,
        only_deleted: bool = False,
    ) -> QuerySet[Any]:
        """Return the base QuerySet for this model, handling ``SoftDeleteModel`` modes."""
        qs = self.model.objects
        if self.supports_soft_delete:
            if only_deleted:
                return qs.only_deleted()
            if include_deleted:
                return qs.with_deleted()
        return qs

    def get_action(self, name: str) -> AdminAction | None:
        """Look up a registered ``AdminAction`` by ``name``."""
        for action in self.actions:
            if action.name == name:
                return action
        return None

    def get_readonly_fields(self) -> set[str]:
        """Return all field names that cannot be modified via admin forms/APIs."""
        readonly = set(self.readonly_fields)
        if self.model._meta.pk_name:
            readonly.add(self.model._meta.pk_name)
        for fname, field in self.model._meta.fields.items():
            if not field.editable or field.auto_now or field.auto_now_add:
                readonly.add(fname)
        return readonly

    def serialize_instance(self, obj: Any) -> dict[str, Any]:
        """Serialize a model instance safely with sensitive fields excluded."""
        return serialize_model(obj, exclude=self.exclude_fields)

    def field_metadata(self) -> list[dict[str, Any]]:
        """Return structured metadata describing editable and displayable model fields."""
        excluded = set(self.exclude_fields)
        readonly = self.get_readonly_fields()
        meta_list: list[dict[str, Any]] = []
        for fname, field in self.model._meta.fields.items():
            if fname in excluded:
                continue
            py_type = getattr(field, "python_type", None)
            type_name = py_type.__name__ if isinstance(py_type, type) else "str"
            choices: list[Any] = []
            if field.choices:
                for item in field.choices:
                    if isinstance(item, tuple) and len(item) >= 2:
                        choices.append({"value": item[0], "label": str(item[1])})
                    else:
                        choices.append({"value": item, "label": str(item)})
            meta_list.append(
                {
                    "name": fname,
                    "column_name": field.column_name,
                    "type": type_name,
                    "pg_type": field.pg_type(),
                    "primary_key": bool(field.primary_key),
                    "nullable": bool(field.nullable),
                    "readonly": fname in readonly,
                    "max_length": field.max_length,
                    "help_text": field.help_text,
                    "choices": choices,
                }
            )
        return meta_list

    def to_summary(self) -> dict[str, Any]:
        """Return JSON-serializable metadata describing this ``ModelAdmin``."""
        return {
            "slug": self.slug,
            "label": self.label,
            "model_name": self.model.__name__,
            "table_name": self.model._meta.table_name,
            "pk_name": self.model._meta.pk_name,
            "list_display": list(self.list_display),
            "search_fields": list(self.search_fields),
            "list_filter": list(self.list_filter),
            "ordering": list(self.ordering),
            "readonly_fields": sorted(self.get_readonly_fields()),
            "can_delete": self.can_delete,
            "can_create": self.can_create,
            "can_edit": self.can_edit,
            "supports_soft_delete": bool(self.supports_soft_delete),
            "per_page": self.per_page,
            "actions": [
                {
                    "name": act.name,
                    "label": act.label,
                    "requires_confirmation": act.requires_confirmation,
                    "description": act.description,
                }
                for act in self.actions
            ],
            "fields": self.field_metadata(),
        }


class AdminSite:
    """Central registry of ``ModelAdmin`` configurations for an application."""

    def __init__(self, *, name: str = "admin", title: str = "Crapload Control Plane") -> None:
        self.name = name
        self.title = title
        self._by_model: dict[type[Model], ModelAdmin] = {}
        self._by_slug: dict[str, ModelAdmin] = {}

    def register(
        self,
        model: type[Model] | None = None,
        admin_class: type[ModelAdmin] | None = None,
        **options: Any,
    ) -> Any:
        """Register ``model`` with ``admin_class``/``options`` or act as a decorator."""
        if model is None:

            def _model_decorator(target: type[Model]) -> type[Model]:
                self.register(target, admin_class=admin_class, **options)
                return target

            return _model_decorator

        if not (isinstance(model, type) and issubclass(model, Model)):
            raise TypeError(f"Expected an ORM Model subclass, got {model!r}")

        cls = admin_class or ModelAdmin
        if not (isinstance(cls, type) and issubclass(cls, ModelAdmin)):
            raise TypeError(f"admin_class must be a ModelAdmin subclass, got {admin_class!r}")

        instance = cls(model, site=self, **options)
        old = self._by_model.get(model)
        if old is not None and old.slug != instance.slug:
            self._by_slug.pop(old.slug, None)

        self._by_model[model] = instance
        self._by_slug[instance.slug] = instance
        return instance

    def unregister(self, model: type[Model] | str) -> ModelAdmin | None:
        """Remove a model registration by Model class or slug."""
        admin = self.get_admin(model)
        if admin is None:
            return None
        self._by_model.pop(admin.model, None)
        self._by_slug.pop(admin.slug, None)
        return admin

    def get_admin(self, slug_or_model: str | type[Model]) -> ModelAdmin | None:
        """Look up a registered ``ModelAdmin`` by URL slug, model name, or Model class."""
        if isinstance(slug_or_model, str):
            key = slug_or_model.strip().lower()
            if key in self._by_slug:
                return self._by_slug[key]
            for admin in self._by_model.values():
                if admin.model.__name__.lower() == key:
                    return admin
            return None
        return self._by_model.get(slug_or_model)

    def registered_models(self) -> list[ModelAdmin]:
        """Return all registered ``ModelAdmin`` instances in registration order."""
        return list(self._by_model.values())

    def clear(self) -> None:
        """Clear all registered models from this ``AdminSite``."""
        self._by_model.clear()
        self._by_slug.clear()


admin_site = AdminSite()
register = admin_site.register

__all__ = [
    "AdminAction",
    "AdminSite",
    "ModelAdmin",
    "admin_site",
    "register",
]
