"""Wire RPC dispatcher, tag invalidation, and TypeScript @backend codegen."""

from __future__ import annotations

from crapload.wire.codegen import generate_backend_ts
from crapload.wire.rpc import RPCDispatcher, invalidate_tags

__all__ = [
    "RPCDispatcher",
    "generate_backend_ts",
    "invalidate_tags",
]
