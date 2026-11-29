"""In-process ASGI testing utilities, factories, seeders, and ephemeral DB transactions."""

from __future__ import annotations

from crapload.db.profiler import assert_max_queries
from crapload.testing.architecture import (
    BANNED_THIRD_PARTY_MODULES,
    check_app_slice_boundaries,
    check_framework_layer_boundaries,
    check_skinny_views,
)
from crapload.testing.client import TestClient, TestResponse, TestWebSocket
from crapload.testing.factories import (
    LazyFunction,
    ModelFactory,
    Seeder,
    SeederRegistry,
    Sequence,
    default_seeder_registry,
    ephemeral_db_transaction,
    fake_email,
    fake_slug,
    fake_timestamp,
    fake_ulid,
)

__all__ = [
    "BANNED_THIRD_PARTY_MODULES",
    "LazyFunction",
    "ModelFactory",
    "Seeder",
    "SeederRegistry",
    "Sequence",
    "TestClient",
    "TestResponse",
    "TestWebSocket",
    "assert_max_queries",
    "check_app_slice_boundaries",
    "check_framework_layer_boundaries",
    "check_skinny_views",
    "default_seeder_registry",
    "ephemeral_db_transaction",
    "fake_email",
    "fake_slug",
    "fake_timestamp",
    "fake_ulid",
]
