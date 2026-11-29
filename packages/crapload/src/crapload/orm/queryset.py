"""Immutable lazy QuerySet, Q expressions, pagination, and ORM exceptions."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from crapload.db.dialect import VECTOR_DISTANCE_OPS, format_vector, quote_ident
from crapload.orm.fields import Field, ForeignKey, SearchVectorField, ValidationError, utc_now

if TYPE_CHECKING:
    from crapload.db.pool import DatabasePool
    from crapload.orm.models import Model

_default_db: DatabasePool | None = None

_LOOKUPS = frozenset(
    {
        "exact",
        "iexact",
        "contains",
        "icontains",
        "startswith",
        "endswith",
        "gt",
        "gte",
        "lt",
        "lte",
        "in",
        "isnull",
        "range",
    }
)


class DoesNotExist(Exception):
    """Raised when a query expected a row but found none."""


class MultipleObjectsReturned(Exception):
    """Raised when a query expected one row but found multiple."""


def set_default_db(db: DatabasePool | None) -> None:
    """Bind a default DatabasePool used when QuerySet/Model methods omit db=..."""
    global _default_db
    _default_db = db


def get_default_db() -> DatabasePool:
    """Return the bound default DatabasePool or raise RuntimeError."""
    if _default_db is None:
        raise RuntimeError("No database pool configured. Pass db=... or call set_default_db(pool).")
    return _default_db


@dataclass(slots=True, frozen=True)
class Page[T: "Model"]:
    """Paginated query result container."""

    items: list[T]
    total: int
    page: int
    page_size: int
    pages: int
    has_next: bool
    has_prev: bool


class Q:
    """Composable boolean expression node for ORM WHERE clauses."""

    AND = "AND"
    OR = "OR"

    def __init__(
        self,
        *children: Q,
        _connector: str = AND,
        _negated: bool = False,
        **kwargs: Any,
    ) -> None:
        self.children: tuple[Q | tuple[str, Any], ...] = tuple(children) + tuple(kwargs.items())
        self.connector = _connector
        self.negated = _negated

    def __and__(self, other: Q) -> Q:
        if not isinstance(other, Q):
            return NotImplemented
        return self._combine(other, self.AND)

    def __or__(self, other: Q) -> Q:
        if not isinstance(other, Q):
            return NotImplemented
        return self._combine(other, self.OR)

    def __invert__(self) -> Q:
        return Q(
            *[c for c in self.children if isinstance(c, Q)],
            _connector=self.connector,
            _negated=not self.negated,
            **{c[0]: c[1] for c in self.children if isinstance(c, tuple)},
        )

    def _combine(self, other: Q, connector: str) -> Q:
        if not self.children:
            return other
        if not other.children:
            return self
        return Q(self, other, _connector=connector)

    def is_empty(self) -> bool:
        return len(self.children) == 0


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _unwrap_fk_value(field: Field, value: Any) -> Any:
    if isinstance(field, ForeignKey) and hasattr(value, "_meta"):
        return value.pk
    return value


def _resolve_field_by_name(model: type[Model], key: str) -> Field | None:
    if key in model._meta.fields:
        return model._meta.fields[key]
    for field in model._meta.fields.values():
        if field.column_name == key:
            return field
    return None


@dataclass(slots=True)
class _JoinSpec:
    alias: str
    table: str
    left_alias: str
    left_col: str
    right_col: str
    target_model: type[Model]
    rel_path: str


class QuerySet[T: "Model"]:
    """Immutable, lazy, parameterized SQL query builder and async executor."""

    def __init__(
        self,
        model: type[T],
        *,
        where: Q | None = None,
        order_by: tuple[str, ...] = (),
        limit: int | None = None,
        offset: int | None = None,
        only: tuple[str, ...] = (),
        select_related: tuple[str, ...] = (),
        search_clause: tuple[str, str] | None = None,
        nearest_clause: tuple[str, str, str] | None = None,
        soft_delete_mode: str = "all",
    ) -> None:
        self._model = model
        self._where = where
        self._order_by = order_by
        self._limit = limit
        self._offset = offset
        self._only = only
        self._select_related = select_related
        self._search_clause = search_clause
        self._nearest_clause = nearest_clause
        self._soft_delete_mode = soft_delete_mode

    def _clone(
        self,
        *,
        where: Q | None = None,
        order_by: tuple[str, ...] | None = None,
        limit: int | None = None,
        offset: int | None = None,
        only: tuple[str, ...] | None = None,
        select_related: tuple[str, ...] | None = None,
        search_clause: tuple[str, str] | None = None,
        nearest_clause: tuple[str, str, str] | None = None,
        soft_delete_mode: str | None = None,
    ) -> QuerySet[T]:
        return QuerySet(
            self._model,
            where=self._where if where is None else where,
            order_by=self._order_by if order_by is None else order_by,
            limit=self._limit if limit is None else limit,
            offset=self._offset if offset is None else offset,
            only=self._only if only is None else only,
            select_related=self._select_related if select_related is None else select_related,
            search_clause=self._search_clause if search_clause is None else search_clause,
            nearest_clause=self._nearest_clause if nearest_clause is None else nearest_clause,
            soft_delete_mode=(
                self._soft_delete_mode if soft_delete_mode is None else soft_delete_mode
            ),
        )

    def _combine_where(self, added: Q) -> Q:
        if added.is_empty():
            return self._where if self._where is not None else Q()
        if self._where is None or self._where.is_empty():
            return added
        return self._where & added

    def filter(self, *q_objs: Q, **kwargs: Any) -> QuerySet[T]:
        """Return a new QuerySet narrowed by the given Q objects and keyword lookups."""
        combined = Q(*q_objs, **kwargs)
        return self._clone(where=self._combine_where(combined))

    def exclude(self, *q_objs: Q, **kwargs: Any) -> QuerySet[T]:
        """Return a new QuerySet excluding rows matching the given Q objects / lookups."""
        combined = ~Q(*q_objs, **kwargs)
        return self._clone(where=self._combine_where(combined))

    def order_by(self, *fields: str) -> QuerySet[T]:
        """Return a new QuerySet ordered by the given field names (prefix '-' for DESC)."""
        for spec in fields:
            name = spec[1:] if spec.startswith("-") else spec
            if _resolve_field_by_name(self._model, name) is None:
                raise ValueError(f"Unknown order_by field {name!r} on {self._model.__name__}")
        return self._clone(order_by=tuple(fields))

    def limit(self, n: int) -> QuerySet[T]:
        if n < 0:
            raise ValueError("limit must be >= 0")
        return self._clone(limit=n)

    def offset(self, n: int) -> QuerySet[T]:
        if n < 0:
            raise ValueError("offset must be >= 0")
        return self._clone(offset=n)

    def only(self, *fields: str) -> QuerySet[T]:
        """Restrict selected columns to the specified model fields (plus PK)."""
        for name in fields:
            if _resolve_field_by_name(self._model, name) is None:
                raise ValueError(f"Unknown field {name!r} on {self._model.__name__}")
        return self._clone(only=tuple(fields))

    def select_related(self, *relations: str) -> QuerySet[T]:
        """Eagerly LEFT OUTER JOIN ForeignKey relations in the same SELECT."""
        for rel in relations:
            field = self._model._meta.fields.get(rel)
            if not isinstance(field, ForeignKey):
                raise ValueError(
                    f"{rel!r} is not a ForeignKey on {self._model.__name__}"
                )
        merged = tuple(dict.fromkeys((*self._select_related, *relations)))
        return self._clone(select_related=merged)

    def search(self, query: str, field: str | None = None) -> QuerySet[T]:
        """Apply PostgreSQL full-text search using websearch_to_tsquery and ts_rank."""
        if field is not None:
            resolved = _resolve_field_by_name(self._model, field)
            if resolved is None:
                raise ValueError(f"Unknown search field {field!r} on {self._model.__name__}")
            col_name = resolved.column_name
        else:
            search_field: Field | None = None
            for candidate in self._model._meta.fields.values():
                if isinstance(candidate, SearchVectorField):
                    search_field = candidate
                    break
            if search_field is None:
                raise ValueError(
                    f"No SearchVectorField found on {self._model.__name__}; pass field=..."
                )
            col_name = search_field.column_name
        return self._clone(search_clause=(col_name, query))

    def nearest(
        self,
        field: str,
        embedding: list[float] | tuple[float, ...],
        *,
        metric: str = "cosine",
        limit: int | None = None,
    ) -> QuerySet[T]:
        """Order results by pgvector distance (<=> cosine, <-> l2, <#> ip) and optionally limit."""
        resolved = _resolve_field_by_name(self._model, field)
        if resolved is None:
            raise ValueError(f"Unknown vector field {field!r} on {self._model.__name__}")
        op = VECTOR_DISTANCE_OPS.get(metric.lower())
        if op is None:
            raise ValueError(
                f"Unsupported vector distance metric {metric!r}; expected one of: cosine, l2, ip"
            )
        if limit is not None and limit < 0:
            raise ValueError("limit must be >= 0")
        vector_literal = format_vector(embedding)
        return self._clone(
            nearest_clause=(resolved.column_name, op, vector_literal),
            limit=limit,
        )

    def with_deleted(self) -> QuerySet[T]:
        """Return a QuerySet that includes soft-deleted rows."""
        if _resolve_field_by_name(self._model, "deleted_at") is None:
            raise ValueError(f"{self._model.__name__} does not have a 'deleted_at' field")
        return self._clone(soft_delete_mode="all")

    def only_deleted(self) -> QuerySet[T]:
        """Return a QuerySet restricted to soft-deleted rows."""
        if _resolve_field_by_name(self._model, "deleted_at") is None:
            raise ValueError(f"{self._model.__name__} does not have a 'deleted_at' field")
        return self._clone(soft_delete_mode="only")

    def _ensure_join(
        self,
        joins: dict[str, _JoinSpec],
        rel_parts: Sequence[str],
    ) -> tuple[str, type[Model]]:
        current_model: type[Model] = self._model
        current_alias = current_model._meta.table_name
        acc_path: list[str] = []

        for rel_name in rel_parts:
            acc_path.append(rel_name)
            path_key = "__".join(acc_path)
            if path_key in joins:
                spec = joins[path_key]
                current_alias = spec.alias
                current_model = spec.target_model
                continue

            fk = current_model._meta.fields.get(rel_name)
            if not isinstance(fk, ForeignKey):
                raise ValueError(
                    f"Cannot traverse non-ForeignKey {rel_name!r} on {current_model.__name__}"
                )
            target_model = fk.resolve_target()
            target_pk = target_model._meta.pk_name
            if not target_pk:
                raise ValueError(f"Target model {target_model.__name__} has no primary key")
            target_pk_col = target_model._meta.fields[target_pk].column_name
            alias = f"_rel_{path_key}"
            joins[path_key] = _JoinSpec(
                alias=alias,
                table=target_model._meta.table_name,
                left_alias=current_alias,
                left_col=fk.column_name,
                right_col=target_pk_col,
                target_model=target_model,
                rel_path=path_key,
            )
            current_alias = alias
            current_model = target_model

        return current_alias, current_model

    def _compile_lookup(
        self,
        key: str,
        value: Any,
        joins: dict[str, _JoinSpec],
    ) -> tuple[str, list[Any]]:
        parts = key.split("__")
        if len(parts) > 1 and parts[-1] in _LOOKUPS:
            lookup = parts[-1]
            field_path = parts[:-1]
        else:
            lookup = "exact"
            field_path = parts

        if len(field_path) > 1:
            table_alias, target_model = self._ensure_join(joins, field_path[:-1])
            field_name = field_path[-1]
        else:
            table_alias = self._model._meta.table_name
            target_model = self._model
            field_name = field_path[0]

        field = _resolve_field_by_name(target_model, field_name)
        if field is None:
            raise ValueError(f"Unknown field {field_name!r} on {target_model.__name__}")

        col_sql = f"{quote_ident(table_alias)}.{quote_ident(field.column_name)}"

        if lookup == "exact":
            val = _unwrap_fk_value(field, value)
            if val is None:
                return f"{col_sql} IS NULL", []
            ph, param = field.sql_param(val)
            return f"{col_sql} = {ph}", [param]

        if lookup == "iexact":
            return f"LOWER({col_sql}) = LOWER(%s)", [str(value)]

        if lookup == "contains":
            return f"{col_sql} LIKE %s ESCAPE '\\'", [f"%{_escape_like(str(value))}%"]

        if lookup == "icontains":
            return f"{col_sql} ILIKE %s ESCAPE '\\'", [f"%{_escape_like(str(value))}%"]

        if lookup == "startswith":
            return f"{col_sql} LIKE %s ESCAPE '\\'", [f"{_escape_like(str(value))}%"]

        if lookup == "endswith":
            return f"{col_sql} LIKE %s ESCAPE '\\'", [f"%{_escape_like(str(value))}"]

        if lookup == "gt":
            return f"{col_sql} > %s", [_unwrap_fk_value(field, value)]

        if lookup == "gte":
            return f"{col_sql} >= %s", [_unwrap_fk_value(field, value)]

        if lookup == "lt":
            return f"{col_sql} < %s", [_unwrap_fk_value(field, value)]

        if lookup == "lte":
            return f"{col_sql} <= %s", [_unwrap_fk_value(field, value)]

        if lookup == "in":
            vals = [_unwrap_fk_value(field, v) for v in value]
            if not vals:
                return "1 = 0", []
            placeholders = ", ".join(["%s"] * len(vals))
            return f"{col_sql} IN ({placeholders})", vals

        if lookup == "isnull":
            return (f"{col_sql} IS NULL" if value else f"{col_sql} IS NOT NULL"), []

        if lookup == "range":
            seq = list(value)
            if len(seq) != 2:
                raise ValueError(f"range lookup requires exactly 2 values, got {len(seq)}")
            return f"{col_sql} BETWEEN %s AND %s", [
                _unwrap_fk_value(field, seq[0]),
                _unwrap_fk_value(field, seq[1]),
            ]

        raise ValueError(f"Unsupported lookup {lookup!r}")

    def _compile_q(self, node: Q, joins: dict[str, _JoinSpec]) -> tuple[str, list[Any]]:
        if node.is_empty():
            return "", []

        fragments: list[str] = []
        params: list[Any] = []
        for child in node.children:
            if isinstance(child, Q):
                sql, sub_params = self._compile_q(child, joins)
            else:
                sql, sub_params = self._compile_lookup(child[0], child[1], joins)
            if sql:
                fragments.append(sql)
                params.extend(sub_params)

        if not fragments:
            return "", []

        joined = f" {node.connector} ".join(fragments)
        if len(fragments) > 1:
            joined = f"({joined})"
        if node.negated:
            if not (joined.startswith("(") and joined.endswith(")")):
                joined = f"({joined})"
            joined = f"NOT {joined}"
        return joined, params

    def _build_from_and_where(self) -> tuple[dict[str, _JoinSpec], str, list[Any]]:
        joins: dict[str, _JoinSpec] = {}
        for rel in self._select_related:
            self._ensure_join(joins, [rel])

        where_parts: list[str] = []
        params: list[Any] = []

        if self._soft_delete_mode in {"active", "only"}:
            del_field = _resolve_field_by_name(self._model, "deleted_at")
            if del_field is not None:
                tbl = quote_ident(self._model._meta.table_name)
                col = quote_ident(del_field.column_name)
                op = "IS NULL" if self._soft_delete_mode == "active" else "IS NOT NULL"
                where_parts.append(f"{tbl}.{col} {op}")

        if self._where is not None and not self._where.is_empty():
            w_sql, w_params = self._compile_q(self._where, joins)
            if w_sql:
                where_parts.append(w_sql)
                params.extend(w_params)

        if self._search_clause is not None:
            col_name, query = self._search_clause
            tbl = quote_ident(self._model._meta.table_name)
            col = quote_ident(col_name)
            where_parts.append(f"{tbl}.{col} @@ websearch_to_tsquery('english', %s)")
            params.append(query)

        where_sql = " AND ".join(where_parts)
        return joins, where_sql, params

    def _select_columns(self, joins: dict[str, _JoinSpec]) -> list[str]:
        table = self._model._meta.table_name
        tbl_ident = quote_ident(table)

        if self._only:
            pk_name = self._model._meta.pk_name
            selected_names = list(self._only)
            if pk_name and pk_name not in selected_names:
                selected_names.insert(0, pk_name)
            cols: list[str] = []
            seen: set[str] = set()
            for name in selected_names:
                field = _resolve_field_by_name(self._model, name)
                if field is not None and field.column_name not in seen:
                    seen.add(field.column_name)
                    cols.append(f"{tbl_ident}.{quote_ident(field.column_name)}")
        else:
            cols = [
                f"{tbl_ident}.{quote_ident(f.column_name)}"
                for f in self._model._meta.fields.values()
            ]

        for rel in self._select_related:
            spec = joins[rel]
            rel_alias = quote_ident(spec.alias)
            for f in spec.target_model._meta.fields.values():
                alias_col = quote_ident(f"{rel}___{f.column_name}")
                cols.append(f"{rel_alias}.{quote_ident(f.column_name)} AS {alias_col}")

        return cols

    def _joins_sql(self, joins: dict[str, _JoinSpec]) -> str:
        parts: list[str] = []
        for spec in joins.values():
            parts.append(
                f"LEFT OUTER JOIN {quote_ident(spec.table)} AS {quote_ident(spec.alias)} "
                f"ON {quote_ident(spec.left_alias)}.{quote_ident(spec.left_col)} = "
                f"{quote_ident(spec.alias)}.{quote_ident(spec.right_col)}"
            )
        return " ".join(parts)

    def to_sql(self) -> tuple[str, list[Any]]:
        """Compile this QuerySet to a strictly parameterized (sql, params) tuple."""
        joins, where_sql, params = self._build_from_and_where()
        cols = self._select_columns(joins)
        tbl_ident = quote_ident(self._model._meta.table_name)

        sql_parts = [f"SELECT {', '.join(cols)} FROM {tbl_ident}"]
        joins_sql = self._joins_sql(joins)
        if joins_sql:
            sql_parts.append(joins_sql)
        if where_sql:
            sql_parts.append(f"WHERE {where_sql}")

        order_parts: list[str] = []
        if self._search_clause is not None:
            col_name, query = self._search_clause
            order_parts.append(
                f"ts_rank({tbl_ident}.{quote_ident(col_name)}, "
                f"websearch_to_tsquery('english', %s)) DESC"
            )
            params.append(query)

        if self._nearest_clause is not None:
            col_name, op, vector_literal = self._nearest_clause
            order_parts.append(f"{tbl_ident}.{quote_ident(col_name)} {op} %s::vector")
            params.append(vector_literal)

        for spec in self._order_by:
            direction = "DESC" if spec.startswith("-") else "ASC"
            name = spec[1:] if spec.startswith("-") else spec
            field = _resolve_field_by_name(self._model, name)
            if field is None:
                raise ValueError(f"Unknown order_by field {name!r} on {self._model.__name__}")
            order_parts.append(f"{tbl_ident}.{quote_ident(field.column_name)} {direction}")

        if order_parts:
            sql_parts.append(f"ORDER BY {', '.join(order_parts)}")

        if self._limit is not None:
            sql_parts.append("LIMIT %s")
            params.append(self._limit)

        if self._offset is not None:
            sql_parts.append("OFFSET %s")
            params.append(self._offset)

        return " ".join(sql_parts), params

    def _hydrate(self, row: dict[str, Any]) -> T:
        base_data: dict[str, Any] = {}
        for field in self._model._meta.fields.values():
            if field.column_name in row:
                base_data[field.column_name] = field.from_db(row[field.column_name])

        obj = self._model._from_row(base_data)

        for rel in self._select_related:
            fk = self._model._meta.fields[rel]
            if not isinstance(fk, ForeignKey):
                continue
            target_model = fk.resolve_target()
            rel_prefix = f"{rel}___"
            rel_data: dict[str, Any] = {}
            for f in target_model._meta.fields.values():
                aliased = f"{rel_prefix}{f.column_name}"
                if aliased in row:
                    rel_data[f.column_name] = row[aliased]
            pk_name = target_model._meta.pk_name
            pk_col = target_model._meta.fields[pk_name].column_name if pk_name else None
            if pk_col and rel_data.get(pk_col) is None:
                obj._related_cache[rel] = None
            elif rel_data:
                obj._related_cache[rel] = target_model._from_row(rel_data)

        return obj

    async def all(self, db: DatabasePool | None = None) -> list[T]:
        pool = db or get_default_db()
        sql, params = self.to_sql()
        rows = await pool.fetchall(sql, params)
        return [self._hydrate(row) for row in rows]

    async def first(self, db: DatabasePool | None = None) -> T | None:
        qs = self if (self._limit is not None and self._limit <= 1) else self.limit(1)
        items = await qs.all(db=db)
        return items[0] if items else None

    async def get(self, db: DatabasePool | None = None, **kwargs: Any) -> T:
        qs = self.filter(**kwargs) if kwargs else self
        items = await qs.limit(2).all(db=db)
        if not items:
            raise DoesNotExist(f"{self._model.__name__} matching query does not exist")
        if len(items) > 1:
            raise MultipleObjectsReturned(
                f"get() returned more than one {self._model.__name__}"
            )
        return items[0]

    async def count(self, db: DatabasePool | None = None) -> int:
        pool = db or get_default_db()
        joins, where_sql, params = self._build_from_and_where()
        tbl_ident = quote_ident(self._model._meta.table_name)
        sql_parts = [f"SELECT COUNT(*) AS count FROM {tbl_ident}"]
        joins_sql = self._joins_sql(joins)
        if joins_sql:
            sql_parts.append(joins_sql)
        if where_sql:
            sql_parts.append(f"WHERE {where_sql}")
        row = await pool.fetchone(" ".join(sql_parts), params)
        return int(row["count"]) if row else 0

    async def exists(self, db: DatabasePool | None = None) -> bool:
        pool = db or get_default_db()
        joins, where_sql, params = self._build_from_and_where()
        tbl_ident = quote_ident(self._model._meta.table_name)
        sql_parts = [f"SELECT 1 AS exists FROM {tbl_ident}"]
        joins_sql = self._joins_sql(joins)
        if joins_sql:
            sql_parts.append(joins_sql)
        if where_sql:
            sql_parts.append(f"WHERE {where_sql}")
        sql_parts.append("LIMIT 1")
        row = await pool.fetchone(" ".join(sql_parts), params)
        return row is not None

    async def paginate(
        self,
        page: int = 1,
        page_size: int = 20,
        db: DatabasePool | None = None,
    ) -> Page[T]:
        if page < 1:
            raise ValueError("page must be >= 1")
        if page_size < 1:
            raise ValueError("page_size must be >= 1")
        total = await self.count(db=db)
        pages = math.ceil(total / page_size) if total > 0 else 0
        offset = (page - 1) * page_size
        items = await self.limit(page_size).offset(offset).all(db=db)
        return Page(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
            pages=pages,
            has_next=page < pages,
            has_prev=page > 1,
        )

    async def create(self, db: DatabasePool | None = None, **kwargs: Any) -> T:
        obj = self._model(**kwargs)
        await obj.save(db=db)
        return obj

    async def bulk_create(
        self,
        objs: Sequence[T],
        db: DatabasePool | None = None,
    ) -> list[T]:
        if not objs:
            return []
        pool = db or get_default_db()
        fields = list(self._model._meta.fields.values())
        col_names = [quote_ident(f.column_name) for f in fields]
        now = utc_now()

        row_placeholders: list[str] = []
        params: list[Any] = []
        for obj in objs:
            for field in fields:
                if (field.auto_now_add or field.auto_now) and (
                    obj._data.get(field.column_name) is None or field.auto_now
                ):
                    obj._data[field.column_name] = now
            obj.validate()
            ph: list[str] = []
            for field in fields:
                val = obj._data.get(field.column_name)
                placeholder, param = field.sql_param(val)
                ph.append(placeholder)
                params.append(param)
            row_placeholders.append(f"({', '.join(ph)})")

        tbl_ident = quote_ident(self._model._meta.table_name)
        sql = (
            f"INSERT INTO {tbl_ident} ({', '.join(col_names)}) "
            f"VALUES {', '.join(row_placeholders)} RETURNING *"
        )
        rows = await pool.fetchall(sql, params)
        for obj, row in zip(objs, rows, strict=False):
            obj._apply_row(row)
            obj._saved = True
        return list(objs)

    async def update(self, db: DatabasePool | None = None, **kwargs: Any) -> int:
        if not kwargs:
            return 0
        pool = db or get_default_db()
        now = utc_now()

        updates: dict[str, Any] = dict(kwargs)
        for field in self._model._meta.fields.values():
            if field.auto_now and field.name not in updates and field.column_name not in updates:
                updates[field.column_name] = now

        set_clauses: list[str] = []
        set_params: list[Any] = []
        for key, raw_val in updates.items():
            field = _resolve_field_by_name(self._model, key)
            if field is None:
                raise ValueError(f"Unknown field {key!r} on {self._model.__name__}")
            val = _unwrap_fk_value(field, raw_val)
            col_ident = quote_ident(field.column_name)
            ph, param = field.sql_param(val)
            set_clauses.append(f"{col_ident} = {ph}")
            set_params.append(param)

        joins, where_sql, where_params = self._build_from_and_where()
        tbl_ident = quote_ident(self._model._meta.table_name)

        if joins and where_sql:
            pk_name = self._model._meta.pk_name
            if not pk_name:
                raise ValueError(f"{self._model.__name__} requires a primary key for joined update")
            pk_col = quote_ident(self._model._meta.fields[pk_name].column_name)
            sub_sql = (
                f"SELECT {tbl_ident}.{pk_col} FROM {tbl_ident} "
                f"{self._joins_sql(joins)} WHERE {where_sql}"
            )
            sql = f"UPDATE {tbl_ident} SET {', '.join(set_clauses)} WHERE {pk_col} IN ({sub_sql})"
            return await pool.execute(sql, [*set_params, *where_params])

        sql_parts = [f"UPDATE {tbl_ident} SET {', '.join(set_clauses)}"]
        if where_sql:
            sql_parts.append(f"WHERE {where_sql}")
        return await pool.execute(" ".join(sql_parts), [*set_params, *where_params])

    async def delete(self, db: DatabasePool | None = None) -> int:
        pool = db or get_default_db()
        joins, where_sql, where_params = self._build_from_and_where()
        tbl_ident = quote_ident(self._model._meta.table_name)

        if joins and where_sql:
            pk_name = self._model._meta.pk_name
            if not pk_name:
                raise ValueError(f"{self._model.__name__} requires a primary key for joined delete")
            pk_col = quote_ident(self._model._meta.fields[pk_name].column_name)
            sub_sql = (
                f"SELECT {tbl_ident}.{pk_col} FROM {tbl_ident} "
                f"{self._joins_sql(joins)} WHERE {where_sql}"
            )
            sql = f"DELETE FROM {tbl_ident} WHERE {pk_col} IN ({sub_sql})"
            return await pool.execute(sql, where_params)

        sql_parts = [f"DELETE FROM {tbl_ident}"]
        if where_sql:
            sql_parts.append(f"WHERE {where_sql}")
        return await pool.execute(" ".join(sql_parts), where_params)


__all__ = [
    "DoesNotExist",
    "MultipleObjectsReturned",
    "Page",
    "Q",
    "QuerySet",
    "ValidationError",
    "get_default_db",
    "set_default_db",
]
