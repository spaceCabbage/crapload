"""Pure-stdlib typed Auto Dependency Injection engine for Crapload."""

from crapload.di.container import (
    CircularDependencyError,
    DependencyResolutionError,
    Depends,
    DIContainer,
    Provide,
)
from crapload.di.resolver import CompiledCallable, compile_callable, resolve_and_call

__all__ = [
    "CircularDependencyError",
    "CompiledCallable",
    "DIContainer",
    "DependencyResolutionError",
    "Depends",
    "Provide",
    "compile_callable",
    "resolve_and_call",
]
