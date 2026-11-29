"""Deterministic model factories, seeders, and ephemeral DB transaction fixture."""

from __future__ import annotations

import datetime
import itertools
from collections.abc import AsyncGenerator, Callable
from collections.abc import Sequence as SequenceType
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, ClassVar

from crapload.db.dialect import quote_ident
from crapload.orm.fields import EmailField, Field, ForeignKey, JSONField, VectorField
from crapload.orm.models import Model
from crapload.utils.ulid import generate_ulid

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool


def fake_email(seq: int, *, prefix: str = "user", domain: str = "example.com") -> str:
    """Return a deterministic synthetic email address."""
    return f"{prefix}{seq}@{domain}"


def fake_slug(seq: int, *, prefix: str = "item") -> str:
    """Return a deterministic URL-safe slug."""
    return f"{prefix}-{seq}"


def fake_ulid() -> str:
    """Return a fresh ULID identifier."""
    return generate_ulid()


def fake_timestamp(seq: int = 0) -> datetime.datetime:
    """Return a deterministic UTC timestamp offset by ``seq`` seconds."""
    base = datetime.datetime(2026, 1, 1, 0, 0, 0, tzinfo=datetime.UTC)
    return base + datetime.timedelta(seconds=seq)


class Sequence:
    """Declarative factory attribute computed from the factory's sequence counter."""

    def __init__(self, fn: Callable[[int], Any]) -> None:
        self.fn = fn

    def evaluate(self, seq: int) -> Any:
        return self.fn(seq)


class LazyFunction:
    """Declarative factory attribute evaluated on each ``build()`` call."""

    def __init__(self, fn: Callable[[], Any]) -> None:
        self.fn = fn

    def evaluate(self) -> Any:
        return self.fn()


def _truncate(val: str, max_length: int | None) -> str:
    if max_length is not None and len(val) > max_length:
        return val[:max_length]
    return val


def _synthesize_field_value(name: str, field: Field, seq: int) -> Any:
    if isinstance(field, ForeignKey):
        return None
    if isinstance(field, EmailField) or name == "email" or name.endswith("_email"):
        return _truncate(fake_email(seq), field.max_length)
    if name == "slug" or name.endswith("_slug"):
        return _truncate(fake_slug(seq), field.max_length)
    if isinstance(field, JSONField):
        return {}
    if isinstance(field, VectorField):
        return [0.0] * field.dimensions if not field.nullable else None

    py_type = field.python_type
    if py_type is int:
        return seq
    if py_type is float:
        return float(seq)
    if py_type is bool:
        return False
    if py_type is datetime.datetime:
        return fake_timestamp(seq)
    if py_type is datetime.date:
        return fake_timestamp(seq).date()
    if py_type is dict:
        return {}
    if py_type is list:
        return []
    return _truncate(f"{name}_{seq}", field.max_length)


class ModelFactory[T: Model]:
    """Typed, deterministic factory for building and persisting ORM ``Model`` instances."""

    __test__ = False
    model: ClassVar[type[Any]]
    _seq_counter: ClassVar[itertools.count[int]] = itertools.count(1)

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls._seq_counter = itertools.count(1)

    @classmethod
    def reset_sequence(cls, start: int = 1) -> None:
        """Reset this factory's sequence counter to ``start``."""
        cls._seq_counter = itertools.count(start)

    @classmethod
    def next_seq(cls) -> int:
        """Return the next deterministic integer in this factory's sequence."""
        return next(cls._seq_counter)

    @classmethod
    def _resolve_defaults(cls, seq: int, overrides: dict[str, Any]) -> dict[str, Any]:
        model_cls: type[Model] | None = getattr(cls, "model", None)
        if model_cls is None or not (isinstance(model_cls, type) and issubclass(model_cls, Model)):
            raise TypeError(f"{cls.__name__}.model must be set to a concrete Model subclass")

        values: dict[str, Any] = {}
        reserved = {"model", "_seq_counter"}
        for attr_name in dir(cls):
            if attr_name.startswith("_") or attr_name in reserved:
                continue
            if attr_name not in model_cls._meta.fields and not any(
                f"{fname}_id" == attr_name
                for fname, fobj in model_cls._meta.fields.items()
                if isinstance(fobj, ForeignKey)
            ):
                continue
            raw_val = cls.__dict__.get(attr_name)
            if raw_val is None and attr_name not in cls.__dict__:
                # Check inherited factory class attributes
                for base in cls.__mro__:
                    if base is ModelFactory or base is object:
                        break
                    if attr_name in base.__dict__:
                        raw_val = base.__dict__[attr_name]
                        break
            if attr_name not in cls.__dict__ and raw_val is None:
                continue
            if isinstance(raw_val, Sequence):
                values[attr_name] = raw_val.evaluate(seq)
            elif isinstance(raw_val, LazyFunction):
                values[attr_name] = raw_val.evaluate()
            elif callable(raw_val) and not isinstance(raw_val, type):
                values[attr_name] = raw_val()
            else:
                values[attr_name] = raw_val

        values.update(overrides)

        for fname, field in model_cls._meta.fields.items():
            if fname in values:
                continue
            if isinstance(field, ForeignKey) and f"{fname}_id" in values:
                continue
            if field.primary_key or field.auto_now_add or field.auto_now:
                continue
            if field.has_default() or field.nullable:
                continue
            values[fname] = _synthesize_field_value(fname, field, seq)

        return values

    @classmethod
    def build(cls, **overrides: Any) -> T:
        """Instantiate an unsaved model instance with deterministic field values."""
        seq = cls.next_seq()
        attrs = cls._resolve_defaults(seq, overrides)
        return cls.model(**attrs)  # type: ignore[return-value]

    @classmethod
    def build_batch(cls, count: int, **overrides: Any) -> list[T]:
        """Instantiate ``count`` unsaved model instances."""
        if count < 0:
            raise ValueError("count must be >= 0")
        return [cls.build(**overrides) for _ in range(count)]

    @classmethod
    async def create(cls, db: DatabasePool | None = None, **overrides: Any) -> T:
        """Instantiate and persist a model instance to ``db``."""
        instance = cls.build(**overrides)
        await instance.save(db=db)
        return instance

    @classmethod
    async def create_batch(
        cls,
        count: int,
        db: DatabasePool | None = None,
        **overrides: Any,
    ) -> list[T]:
        """Instantiate and persist ``count`` model instances to ``db``."""
        if count < 0:
            raise ValueError("count must be >= 0")
        created: list[T] = []
        for _ in range(count):
            created.append(await cls.create(db=db, **overrides))
        return created


class Seeder:
    """Base class for idempotent database seeders run via ``crapload seed``."""

    name: str = ""
    order: int = 100

    async def run(self, db: DatabasePool | None = None) -> Any:
        """Execute seed operations idempotently."""
        raise NotImplementedError(f"{type(self).__name__} must implement run()")


class SeederRegistry:
    """Ordered registry of ``Seeder`` classes or instances."""

    def __init__(self) -> None:
        self._seeders: dict[str, Seeder] = {}

    def register(self, seeder: Seeder | type[Seeder]) -> Seeder:
        """Register a ``Seeder`` subclass or instance."""
        inst = seeder() if isinstance(seeder, type) else seeder
        if not isinstance(inst, Seeder):
            raise TypeError("Expected a Seeder subclass or instance")
        key = inst.name or type(inst).__name__
        self._seeders[key] = inst
        return inst

    def all(self) -> list[Seeder]:
        """Return registered seeders ordered by ``(order, name)``."""
        return sorted(
            self._seeders.values(),
            key=lambda s: (s.order, s.name or type(s).__name__),
        )

    async def run_all(
        self,
        db: DatabasePool | None = None,
        *,
        names: SequenceType[str] | None = None,
    ) -> list[str]:
        """Run all (or selected) registered seeders and return executed seeder names."""
        target = set(names) if names else None
        executed: list[str] = []
        for seeder in self.all():
            key = seeder.name or type(seeder).__name__
            if target is not None and key not in target:
                continue
            await seeder.run(db=db)
            executed.append(key)
        return executed


default_seeder_registry = SeederRegistry()


_fallback_tx_conn: ContextVar[Any] = ContextVar("_crapload_fallback_tx_conn", default=None)
_fallback_tx_depth: ContextVar[int] = ContextVar("_crapload_fallback_tx_depth", default=0)


@asynccontextmanager
async def ephemeral_db_transaction(pool: DatabasePool) -> AsyncGenerator[Any]:
    """Run a test block in an isolated transaction + savepoint and roll back on exit."""
    if hasattr(pool, "ephemeral_transaction"):
        async with pool.ephemeral_transaction() as conn:
            yield conn
        return

    existing = _fallback_tx_conn.get()
    if existing is not None:
        depth = _fallback_tx_depth.get() + 1
        sp_name = quote_ident(f"_crapload_ephemeral_{depth}")
        await existing.execute(f"SAVEPOINT {sp_name}")
        depth_token = _fallback_tx_depth.set(depth)
        try:
            yield existing
        finally:
            try:
                if not getattr(existing, "closed", False):
                    await existing.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                    await existing.execute(f"RELEASE SAVEPOINT {sp_name}")
            finally:
                _fallback_tx_depth.reset(depth_token)
        return

    async with pool.acquire() as conn:
        await conn.execute("BEGIN")
        sp_name = quote_ident("_crapload_ephemeral_1")
        await conn.execute(f"SAVEPOINT {sp_name}")
        conn_token = _fallback_tx_conn.set(conn)
        depth_token = _fallback_tx_depth.set(1)
        try:
            yield conn
        finally:
            try:
                if not getattr(conn, "closed", False):
                    await conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                    await conn.execute("ROLLBACK")
            finally:
                _fallback_tx_depth.reset(depth_token)
                _fallback_tx_conn.reset(conn_token)


__all__ = [
    "LazyFunction",
    "ModelFactory",
    "Seeder",
    "SeederRegistry",
    "Sequence",
    "default_seeder_registry",
    "ephemeral_db_transaction",
    "fake_email",
    "fake_slug",
    "fake_timestamp",
    "fake_ulid",
]
