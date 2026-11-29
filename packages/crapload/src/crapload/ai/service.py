"""Pluggable AI service layer (Gemini default with drop-in provider registry)."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Callable, Sequence
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from crapload.ai.client import AIChunk, AIClient, AIError, AIResponse, stream_to_live_socket
from crapload.ai.models import AIUsageRecord

if TYPE_CHECKING:
    from crapload.config import Settings
    from crapload.db.pool import DatabasePool


@runtime_checkable
class AIProviderProtocol(Protocol):
    """Contract implemented by built-in ``AIClient`` and custom drop-in providers."""

    provider: str
    model: str

    async def complete(
        self,
        messages: Sequence[dict[str, Any]],
        **kwargs: Any,
    ) -> AIResponse: ...

    async def complete_json(
        self,
        messages: Sequence[dict[str, Any]],
        **kwargs: Any,
    ) -> Any: ...

    def stream(
        self,
        messages: Sequence[dict[str, Any]],
        **kwargs: Any,
    ) -> AsyncIterator[AIChunk]: ...


type ProviderFactory = Callable[..., AIProviderProtocol]


class AIProviderRegistry:
    """Registry mapping provider names (``gemini``, ``openai``, custom) to factories."""

    def __init__(self) -> None:
        self._factories: dict[str, ProviderFactory] = {}

    def register(self, name: str, factory: ProviderFactory) -> None:
        """Register or override an AI provider factory by lowercase name."""
        key = name.strip().lower()
        if not key:
            raise ValueError("Provider name cannot be empty")
        self._factories[key] = factory

    def available(self) -> list[str]:
        """Return sorted list of registered provider names."""
        return sorted(self._factories)

    def create(
        self,
        name: str,
        *,
        settings: Settings | None = None,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        **kwargs: Any,
    ) -> AIProviderProtocol:
        """Instantiate the named AI provider from explicit kwargs or ``Settings``."""
        key = name.strip().lower() or "gemini"
        factory = self._factories.get(key)
        if factory is None:
            available = ", ".join(self.available()) or "none"
            raise AIError(
                f"Unknown AI provider {name!r}; registered providers: {available}",
                provider=key,
            )
        return factory(
            provider=key,
            settings=settings,
            model=model,
            api_key=api_key,
            base_url=base_url,
            **kwargs,
        )


def _builtin_factory(
    *,
    provider: str,
    settings: Settings | None = None,
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    **kwargs: Any,
) -> AIClient:
    resolved_key = api_key or ""
    resolved_model = model or (settings.ai_model if settings is not None else None) or None
    resolved_base = base_url

    if settings is not None and not resolved_key:
        if provider == "gemini":
            resolved_key = settings.gemini_api_key
        elif provider == "openai":
            resolved_key = settings.openai_api_key
        elif provider == "anthropic":
            resolved_key = settings.anthropic_api_key
        elif provider == "ollama":
            resolved_base = resolved_base or settings.ollama_base_url

    return AIClient(
        provider=provider,
        api_key=resolved_key,
        model=resolved_model,
        base_url=resolved_base,
        **kwargs,
    )


default_ai_providers = AIProviderRegistry()
for _builtin_name in ("gemini", "openai", "anthropic", "ollama"):
    default_ai_providers.register(_builtin_name, _builtin_factory)


class AIService:
    """High-level application AI service defaulting to Gemini with drop-in swaps."""

    def __init__(
        self,
        client: AIProviderProtocol,
        *,
        db: DatabasePool | None = None,
    ) -> None:
        self.client = client
        self.db = db

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        provider: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        registry: AIProviderRegistry | None = None,
        db: DatabasePool | None = None,
        **kwargs: Any,
    ) -> AIService:
        """Build an ``AIService`` using configured ``AI_PROVIDER`` (default ``gemini``)."""
        chosen = (provider or settings.ai_provider or "gemini").strip().lower()
        reg = registry or default_ai_providers
        client = reg.create(
            chosen,
            settings=settings,
            model=model,
            api_key=api_key,
            **kwargs,
        )
        return cls(client, db=db)

    async def _log_usage(
        self,
        resp: AIResponse,
        *,
        feature: str = "assist",
        user_id: str | None = None,
        workspace_id: str | None = None,
        db: DatabasePool | None = None,
    ) -> None:
        target_db = db or self.db
        if target_db is None:
            return
        with contextlib.suppress(Exception):
            await AIUsageRecord.objects.create(
                db=target_db,
                provider=resp.provider or getattr(self.client, "provider", "gemini"),
                model=resp.model or getattr(self.client, "model", ""),
                feature=feature,
                user_id=user_id,
                workspace_id=workspace_id,
                prompt_tokens=int(resp.prompt_tokens or 0),
                completion_tokens=int(resp.completion_tokens or 0),
                total_tokens=int(resp.total_tokens or 0),
            )

    async def complete(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        feature: str = "assist",
        user_id: str | None = None,
        workspace_id: str | None = None,
        db: DatabasePool | None = None,
        **kwargs: Any,
    ) -> AIResponse:
        """Execute a completion via the configured AI provider and log usage."""
        resp = await self.client.complete(messages, **kwargs)
        await self._log_usage(
            resp,
            feature=feature,
            user_id=user_id,
            workspace_id=workspace_id,
            db=db,
        )
        return resp

    async def complete_json(
        self,
        messages: Sequence[dict[str, Any]],
        **kwargs: Any,
    ) -> Any:
        """Execute a JSON-structured completion via the configured AI provider."""
        return await self.client.complete_json(messages, **kwargs)

    async def stream(
        self,
        messages: Sequence[dict[str, Any]],
        **kwargs: Any,
    ) -> AsyncIterator[AIChunk]:
        """Yield incremental ``AIChunk`` tokens from the configured AI provider."""
        async for chunk in self.client.stream(messages, **kwargs):
            yield chunk

    async def stream_to_channel(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        live_socket: Any,
        target: str,
        feature: str = "stream",
        user_id: str | None = None,
        workspace_id: str | None = None,
        db: DatabasePool | None = None,
        **kwargs: Any,
    ) -> AIResponse:
        """Stream AI chunks straight to a ``LiveView`` target and log usage."""
        resp = await stream_to_live_socket(
            self.client.stream(messages, **kwargs),
            live_socket,
            target,
        )
        await self._log_usage(
            resp,
            feature=feature,
            user_id=user_id,
            workspace_id=workspace_id,
            db=db,
        )
        return resp


__all__ = [
    "AIProviderProtocol",
    "AIProviderRegistry",
    "AIService",
    "ProviderFactory",
    "default_ai_providers",
]
