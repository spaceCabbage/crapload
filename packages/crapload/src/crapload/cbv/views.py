"""DRF-inspired async Class-Based Views (APIView, ResourceView, ActionView)."""

from __future__ import annotations

import base64
import binascii
import inspect
import json
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any

from crapload.cbv.permissions import BasePermission, IsAuthenticated, check_permissions
from crapload.cbv.schema import Schema, _get_schema_fields, serialize_model
from crapload.cbv.throttling import ScopedRateThrottle
from crapload.di import compile_callable, resolve_and_call
from crapload.http.exceptions import BadRequestError, MethodNotAllowedError, NotFoundError
from crapload.http.response import JSONResponse, Response
from crapload.orm.queryset import DoesNotExist, MultipleObjectsReturned

if TYPE_CHECKING:
    from crapload.http.request import Request
    from crapload.orm.models import Model
    from crapload.orm.queryset import QuerySet


def encode_cursor(sort_value: str, pk: str) -> str:
    """Encode a keyset pagination cursor token as URL-safe base64 JSON."""
    payload = json.dumps({"v": str(sort_value), "id": str(pk)}, separators=(",", ":")).encode(
        "utf-8"
    )
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_cursor(token: str) -> tuple[str, str]:
    """Decode a cursor created by ``encode_cursor`` or raise ``BadRequestError``."""
    cleaned = token.strip()
    if not cleaned:
        raise BadRequestError("Empty pagination cursor", code="invalid_cursor")
    padding = "=" * (-len(cleaned) % 4)
    try:
        raw = base64.urlsafe_b64decode(cleaned + padding).decode("utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict) or "id" not in data:
            raise ValueError("Missing id")
        return str(data.get("v", "")), str(data["id"])
    except (ValueError, UnicodeDecodeError, binascii.Error, json.JSONDecodeError) as exc:
        raise BadRequestError("Invalid pagination cursor", code="invalid_cursor") from exc


def _wrap_response(result: Any) -> Response:
    if isinstance(result, Response):
        return result
    if isinstance(result, (dict, list)):
        return JSONResponse(result)
    if result is None:
        return Response(status_code=204)
    raise TypeError(f"View returned unsupported type {type(result).__name__}")


class APIView:
    """Base class-based view with secure-by-default permissions and throttling."""

    permission_classes: Sequence[BasePermission | type[BasePermission]] = (IsAuthenticated,)
    throttle_classes: Sequence[ScopedRateThrottle | type[ScopedRateThrottle]] = ()
    http_method_names: tuple[str, ...] = (
        "get",
        "post",
        "put",
        "patch",
        "delete",
        "options",
        "head",
    )

    def __init__(self, **kwargs: Any) -> None:
        for key, value in kwargs.items():
            setattr(self, key, value)
        self.request: Request | None = None
        self.kwargs: dict[str, Any] = {}

    @classmethod
    def allowed_methods(cls) -> list[str]:
        """Return uppercase HTTP method names implemented by this view class."""
        methods: list[str] = []
        for method in cls.http_method_names:
            if hasattr(cls, method):
                methods.append(method.upper())
        if "GET" in methods and "HEAD" not in methods:
            methods.append("HEAD")
        return methods

    def get_permissions(self) -> Sequence[BasePermission | type[BasePermission]]:
        """Return permission classes/instances evaluated for this view."""
        return self.permission_classes

    def get_throttles(self) -> list[ScopedRateThrottle]:
        """Instantiate throttle classes/instances configured for this view."""
        return [t() if isinstance(t, type) else t for t in self.throttle_classes]

    async def check_throttles(self, request: Request) -> None:
        """Run all configured throttles before request handling."""
        for throttle in self.get_throttles():
            await throttle.check_throttle(request, self)

    async def initial(self, request: Request, **kwargs: Any) -> None:
        """Run pre-dispatch throttling and view-level permission checks."""
        await self.check_throttles(request)
        await check_permissions(self.get_permissions(), request, self)

    async def options(self, request: Request, **kwargs: Any) -> Response:
        """Default OPTIONS handler advertising allowed HTTP methods."""
        return Response(
            status_code=204,
            headers={"Allow": ", ".join(self.allowed_methods())},
        )

    @classmethod
    def as_view(
        cls, name: str | None = None, **initkwargs: Any
    ) -> Callable[..., Awaitable[Response]]:
        """Compile this CBV into an async route handler callable."""
        for key in initkwargs:
            if key in cls.http_method_names:
                raise TypeError(
                    f"Method name {key!r} cannot be passed as an initkwarg to {cls.__name__}.as_view()"
                )
            if not hasattr(cls, key):
                raise TypeError(f"{cls.__name__}() received an invalid keyword {key!r}")

        async def view(request: Request, **kwargs: Any) -> Response:
            instance = cls(**initkwargs)
            instance.request = request
            instance.kwargs = dict(kwargs) if kwargs else dict(request.path_params)

            await instance.initial(request, **instance.kwargs)

            method_name = request.method.lower()
            if method_name not in instance.http_method_names:
                raise MethodNotAllowedError(allowed_methods=instance.allowed_methods())

            handler = getattr(instance, method_name, None)
            if handler is None and method_name == "head":
                handler = getattr(instance, "get", None)
            if handler is None:
                raise MethodNotAllowedError(allowed_methods=instance.allowed_methods())

            app = getattr(request, "app", None)
            di = getattr(app, "di", None)
            method_fn = getattr(type(instance), handler.__name__, handler)
            compiled = compile_callable(
                method_fn,
                skip_self=True,
                owner_type=type(instance),
                known_types=getattr(di, "_known_types_by_name", None),
            )
            if compiled.uses_di:
                result = await resolve_and_call(
                    handler,
                    container=di,
                    request=request,
                    app=app,
                    extra_kwargs=instance.kwargs,
                    bound_self=instance,
                )
            else:
                result = handler(request, **instance.kwargs)
                if inspect.isawaitable(result):
                    result = await result
            return _wrap_response(result)

        view.view_class = cls  # type: ignore[attr-defined]
        view.allowed_methods = cls.allowed_methods()  # type: ignore[attr-defined]
        view.__name__ = name or cls.__name__
        view.__qualname__ = f"{cls.__qualname__}.as_view"
        view.__doc__ = cls.__doc__
        return view


class GenericAPIView(APIView):
    """Generic model-backed CBV with queryset, object lookup, and schema serialization."""

    model: type[Model] | None = None
    queryset: QuerySet[Any] | None = None
    input_schema: type[Schema] | None = None
    output_schema: type[Schema] | None = None
    lookup_field: str = "id"
    lookup_url_kwarg: str | None = None
    page_size: int = 20
    pagination_mode: str = "offset"
    cursor_field: str = "id"
    invalidate_channels: Sequence[str] = ()

    def get_invalidate_channels(self) -> Sequence[str]:
        """Return channel/tag names invalidated on mutations for this view."""
        return self.invalidate_channels

    async def _emit_invalidation(self, *, force: bool = False) -> None:
        if getattr(self, "_did_invalidate", False) and not force:
            return
        channels = tuple(str(ch) for ch in self.get_invalidate_channels() if str(ch))
        if not channels:
            return
        self._did_invalidate = True
        app = getattr(self.request, "app", None) if self.request is not None else None
        hub = getattr(app, "ws_hub", None) if app is not None else None
        from crapload.wire.rpc import invalidate_tags

        await invalidate_tags(*channels, hub=hub)

    def get_queryset(self, request: Request) -> QuerySet[Any]:
        """Return the base QuerySet for this view."""
        if self.queryset is not None:
            return self.queryset
        if self.model is not None:
            return self.model.objects
        raise RuntimeError(f"{type(self).__name__} must define 'model' or 'queryset'")

    def _lookup_value(self, request: Request, **kwargs: Any) -> Any | None:
        kwarg = self.lookup_url_kwarg or self.lookup_field
        if kwarg in kwargs:
            return kwargs[kwarg]
        return request.path_params.get(kwarg)

    async def get_object(self, request: Request) -> Any:
        """Fetch and object-permission-check the target model instance."""
        val = self._lookup_value(request, **self.kwargs)
        if val is None:
            raise NotFoundError("Object identifier not provided")
        try:
            obj = await self.get_queryset(request).get(**{self.lookup_field: val})
        except (DoesNotExist, MultipleObjectsReturned) as exc:
            raise NotFoundError("Object not found") from exc

        await check_permissions(self.get_permissions(), request, self, obj=obj)
        return obj

    def serialize(self, obj: Any) -> dict[str, Any]:
        """Serialize a model instance using ``output_schema`` fields when configured."""
        if self.output_schema is not None:
            fields = list(_get_schema_fields(self.output_schema))
            return serialize_model(obj, fields=fields)
        return serialize_model(obj)

    async def parse_input(self, request: Request, *, partial: bool = False) -> dict[str, Any]:
        """Parse and validate JSON request body against ``input_schema`` if configured."""
        data = await request.json()
        if not isinstance(data, dict):
            raise BadRequestError("Request body must be a JSON object")
        if self.input_schema is not None:
            validated = self.input_schema.validate(data, partial=partial)
            return validated.to_dict(exclude_unset=partial)
        return data

    async def perform_create(self, data: dict[str, Any]) -> Any:
        """Persist a newly created model instance."""
        model_cls = self.model or self.get_queryset(self.request)._model  # type: ignore[arg-type]
        obj = await model_cls.objects.create(**data)
        await self._emit_invalidation()
        return obj

    async def perform_update(self, obj: Any, data: dict[str, Any]) -> Any:
        """Apply validated fields to ``obj`` and save it."""
        for key, value in data.items():
            setattr(obj, key, value)
        await obj.save()
        await self._emit_invalidation()
        return obj

    async def perform_destroy(self, obj: Any) -> None:
        """Delete ``obj`` from the database."""
        await obj.delete()
        await self._emit_invalidation()

    async def _paginated_response(self, request: Request) -> JSONResponse:
        try:
            size = int(request.query_params.get("page_size", str(self.page_size)))
        except ValueError as exc:
            raise BadRequestError("Invalid page_size parameter") from exc
        if size < 1:
            raise BadRequestError("Pagination parameters must be >= 1")

        cursor_token = request.query_params.get("cursor", "").strip()
        mode = request.query_params.get("pagination", self.pagination_mode).strip().lower()
        if cursor_token or mode == "cursor":
            qs = self.get_queryset(request)
            if cursor_token:
                cursor_val, cursor_pk = decode_cursor(cursor_token)
                filter_val = cursor_val if cursor_val else cursor_pk
                qs = qs.filter(**{f"{self.cursor_field}__lt": filter_val})
            db = getattr(getattr(request, "app", None), "db", None)
            rows = await qs.limit(size + 1).all(db=db)
            has_more = len(rows) > size
            items_slice = rows[:size]
            next_cursor: str | None = None
            if has_more and items_slice:
                last = items_slice[-1]
                sort_val = getattr(last, self.cursor_field, None) or getattr(last, "pk", "")
                next_cursor = encode_cursor(str(sort_val), str(getattr(last, "pk", sort_val)))
            return JSONResponse(
                {
                    "items": [self.serialize(item) for item in items_slice],
                    "next_cursor": next_cursor,
                    "has_more": has_more,
                    "page_size": size,
                }
            )

        try:
            page_num = int(request.query_params.get("page", "1"))
        except ValueError as exc:
            raise BadRequestError("Invalid pagination parameters") from exc
        if page_num < 1:
            raise BadRequestError("Pagination parameters must be >= 1")

        page = await self.get_queryset(request).paginate(page=page_num, page_size=size)
        return JSONResponse(
            {
                "items": [self.serialize(item) for item in page.items],
                "total": page.total,
                "page": page.page,
                "page_size": page.page_size,
                "pages": page.pages,
                "has_next": page.has_next,
                "has_prev": page.has_prev,
            }
        )


class ListCreateView(GenericAPIView):
    """Collection CBV supporting paginated ``GET`` list and ``POST`` create."""

    async def get(self, request: Request, **kwargs: Any) -> Response:
        """List paginated items."""
        return await self._paginated_response(request)

    async def post(self, request: Request, **kwargs: Any) -> Response:
        """Create a new resource instance."""
        data = await self.parse_input(request, partial=False)
        obj = await self.perform_create(data)
        await self._emit_invalidation()
        return JSONResponse(self.serialize(obj), status_code=201)


class RetrieveUpdateDestroyView(GenericAPIView):
    """Detail CBV supporting ``GET``, ``PUT``, ``PATCH``, and ``DELETE``."""

    async def get(self, request: Request, **kwargs: Any) -> Response:
        """Retrieve a single resource instance."""
        obj = await self.get_object(request)
        return JSONResponse(self.serialize(obj))

    async def put(self, request: Request, **kwargs: Any) -> Response:
        """Full update of a resource instance."""
        obj = await self.get_object(request)
        data = await self.parse_input(request, partial=False)
        updated = await self.perform_update(obj, data)
        await self._emit_invalidation()
        return JSONResponse(self.serialize(updated))

    async def patch(self, request: Request, **kwargs: Any) -> Response:
        """Partial update of a resource instance."""
        obj = await self.get_object(request)
        data = await self.parse_input(request, partial=True)
        updated = await self.perform_update(obj, data)
        await self._emit_invalidation()
        return JSONResponse(self.serialize(updated))

    async def delete(self, request: Request, **kwargs: Any) -> Response:
        """Delete a resource instance."""
        obj = await self.get_object(request)
        await self.perform_destroy(obj)
        await self._emit_invalidation()
        return Response(status_code=204)


class ResourceView(GenericAPIView):
    """Unified collection and detail CBV for RESTful resources."""

    async def list(self, request: Request, **kwargs: Any) -> Response:
        """List paginated items."""
        return await self._paginated_response(request)

    async def create(self, request: Request, **kwargs: Any) -> Response:
        """Create a new resource instance."""
        data = await self.parse_input(request, partial=False)
        obj = await self.perform_create(data)
        await self._emit_invalidation()
        return JSONResponse(self.serialize(obj), status_code=201)

    async def retrieve(self, request: Request, **kwargs: Any) -> Response:
        """Retrieve a single resource instance."""
        obj = await self.get_object(request)
        return JSONResponse(self.serialize(obj))

    async def update(self, request: Request, **kwargs: Any) -> Response:
        """Full update of a single resource instance."""
        obj = await self.get_object(request)
        data = await self.parse_input(request, partial=False)
        updated = await self.perform_update(obj, data)
        await self._emit_invalidation()
        return JSONResponse(self.serialize(updated))

    async def partial_update(self, request: Request, **kwargs: Any) -> Response:
        """Partial update of a single resource instance."""
        obj = await self.get_object(request)
        data = await self.parse_input(request, partial=True)
        updated = await self.perform_update(obj, data)
        await self._emit_invalidation()
        return JSONResponse(self.serialize(updated))

    async def destroy(self, request: Request, **kwargs: Any) -> Response:
        """Delete a single resource instance."""
        obj = await self.get_object(request)
        await self.perform_destroy(obj)
        await self._emit_invalidation()
        return Response(status_code=204)

    async def get(self, request: Request, **kwargs: Any) -> Response:
        if self._lookup_value(request, **kwargs) is not None:
            return await self.retrieve(request, **kwargs)
        return await self.list(request, **kwargs)

    async def post(self, request: Request, **kwargs: Any) -> Response:
        if self._lookup_value(request, **kwargs) is not None:
            raise MethodNotAllowedError(
                allowed_methods=["GET", "PUT", "PATCH", "DELETE", "OPTIONS"]
            )
        return await self.create(request, **kwargs)

    async def put(self, request: Request, **kwargs: Any) -> Response:
        if self._lookup_value(request, **kwargs) is None:
            raise MethodNotAllowedError(allowed_methods=["GET", "POST", "OPTIONS"])
        return await self.update(request, **kwargs)

    async def patch(self, request: Request, **kwargs: Any) -> Response:
        if self._lookup_value(request, **kwargs) is None:
            raise MethodNotAllowedError(allowed_methods=["GET", "POST", "OPTIONS"])
        return await self.partial_update(request, **kwargs)

    async def delete(self, request: Request, **kwargs: Any) -> Response:
        if self._lookup_value(request, **kwargs) is None:
            raise MethodNotAllowedError(allowed_methods=["GET", "POST", "OPTIONS"])
        return await self.destroy(request, **kwargs)


class ActionView(APIView):
    """RPC-style POST action CBV validating payload with optional ``input_schema``."""

    input_schema: type[Schema] | None = None

    async def action(self, request: Request, payload: Any) -> Any:
        """Override in subclasses to execute the action."""
        raise NotImplementedError(f"{type(self).__name__} must implement action()")

    async def post(self, request: Request, **kwargs: Any) -> Response:
        raw = await request.body()
        if not raw.strip() and self.input_schema is None:
            payload: Any = {}
        else:
            data = await request.json()
            payload = self.input_schema.validate(data) if self.input_schema is not None else data

        result = self.action(request, payload)
        if inspect.isawaitable(result):
            result = await result
        return _wrap_response(result)


__all__ = [
    "APIView",
    "ActionView",
    "GenericAPIView",
    "ListCreateView",
    "ResourceView",
    "RetrieveUpdateDestroyView",
]
