"""Crapload provider-agnostic async AI/LLM client, Gemini-default service layer & budgets."""

from crapload.ai.client import (
    AIChunk,
    AIClient,
    AIError,
    AIResponse,
    stream_to_live_socket,
)
from crapload.ai.guards import WithinAIBudget
from crapload.ai.models import AIUsageRecord
from crapload.ai.service import (
    AIProviderProtocol,
    AIProviderRegistry,
    AIService,
    default_ai_providers,
)

__all__ = [
    "AIChunk",
    "AIClient",
    "AIError",
    "AIProviderProtocol",
    "AIProviderRegistry",
    "AIResponse",
    "AIService",
    "AIUsageRecord",
    "WithinAIBudget",
    "default_ai_providers",
    "stream_to_live_socket",
]
