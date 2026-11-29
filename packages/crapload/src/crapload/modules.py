"""Pluggable module abstraction and registry controlled by ``Settings.enabled_modules``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from crapload.config import Settings


class Module:
    """Base unit for toggleable Crapload batteries and feature modules."""

    name: str = ""
    description: str = ""
    default_enabled: bool = True
    models: list[type[Any]] = []
    routes: list[Any] = []

    def __init__(
        self,
        name: str | None = None,
        *,
        description: str | None = None,
        default_enabled: bool | None = None,
        models: list[type[Any]] | None = None,
        routes: list[Any] | None = None,
    ) -> None:
        if name is not None:
            self.name = name
        if description is not None:
            self.description = description
        if default_enabled is not None:
            self.default_enabled = default_enabled
        self.models = list(models) if models is not None else list(type(self).models)
        self.routes = list(routes) if routes is not None else list(type(self).routes)

    async def on_startup(self, app: Any) -> None:
        """Run module initialization when the application starts."""

    async def on_shutdown(self, app: Any) -> None:
        """Run module cleanup when the application shuts down."""


class ModuleRegistry:
    """Registry storing framework/application modules and resolving enabled components."""

    def __init__(self) -> None:
        self._modules: dict[str, Module] = {}

    def register(self, module: Module) -> Module:
        """Register a ``Module`` instance by its unique ``name``."""
        if not module.name:
            raise ValueError("Module.name must be a non-empty string")
        self._modules[module.name] = module
        return module

    def get(self, name: str) -> Module | None:
        """Return a registered module by name, or ``None`` if not registered."""
        return self._modules.get(name)

    def is_enabled(self, name: str, settings: Settings) -> bool:
        """Return True if ``name`` is registered and enabled in ``settings``."""
        if name not in self._modules:
            return False
        return name in settings.enabled_modules

    def enabled_modules(self, settings: Settings) -> list[Module]:
        """Return all registered modules currently enabled by ``settings``."""
        return [
            module
            for module in self._modules.values()
            if self.is_enabled(module.name, settings)
        ]

    def all_models(self, settings: Settings) -> list[type[Any]]:
        """Return all ORM model classes from currently enabled modules."""
        models: list[type[Any]] = []
        for module in self.enabled_modules(settings):
            models.extend(module.models)
        return models

    def all_routes(self, settings: Settings) -> list[Any]:
        """Return all routes from currently enabled modules."""
        routes: list[Any] = []
        for module in self.enabled_modules(settings):
            routes.extend(module.routes)
        return routes
