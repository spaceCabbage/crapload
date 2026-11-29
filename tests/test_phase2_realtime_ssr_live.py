"""Unit & ASGI integration tests for Phase 2: ws, wire, inertia, and live."""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from crapload.cbv import (
    ActionView,
    AllowAny,
    IsAuthenticated,
    ResourceView,
    Schema,
    ScopedRateThrottle,
)
from crapload.config import Settings
from crapload.http import CraploadApp, JSONResponse, Router, path
from crapload.http.metrics import MetricsRegistry, default_registry
from crapload.inertia import BunSSRClient, HeadMeta, PageView
from crapload.live import (
    LiveView,
    compute_html_diff,
    compute_json_patch,
    escape_html,
    html_format,
    safe_html,
)
from crapload.rbac import User
from crapload.testing import TestClient
from crapload.wire import generate_backend_ts, invalidate_tags
from crapload.ws import ChannelHub, PresenceTracker, WebSocketDisconnect, WSProtoCodec


class _TagSchema(Schema):
    label: str


class _TodoIn(Schema):
    title: str
    done: bool = False
    priority: int = 1
    labels: list[str] = []
    meta: dict[str, str] | None = None
    tag: _TagSchema | None = None


class _TodoOut(Schema):
    id: str
    title: str
    done: bool
    priority: int


class _BurstRpcThrottle(ScopedRateThrottle):
    scope = "rpc_burst"
    rate = "3/m"


_TODOS_DB: dict[str, dict[str, Any]] = {}


class _TodoResource(ResourceView):
    permission_classes = (AllowAny,)
    throttle_classes = (_BurstRpcThrottle,)
    input_schema = _TodoIn
    output_schema = _TodoOut
    invalidate_channels = ("todos",)

    async def list(self, request):
        items = list(_TODOS_DB.values())
        return {
            "items": items,
            "total": len(items),
            "page": 1,
            "page_size": 20,
            "pages": 1,
            "has_next": False,
            "has_prev": False,
        }

    async def create(self, request):
        data = await self.parse_input(request, partial=False)
        item_id = f"todo-{len(_TODOS_DB) + 1}"
        record = {"id": item_id, **data}
        _TODOS_DB[item_id] = record
        await self._emit_invalidation()
        return JSONResponse(record, status_code=201)

    async def retrieve(self, request, id: str = ""):
        return _TODOS_DB[id]

    async def partial_update(self, request, id: str = ""):
        data = await self.parse_input(request, partial=True)
        _TODOS_DB[id].update(data)
        await self._emit_invalidation()
        return _TODOS_DB[id]

    async def destroy(self, request, id: str = ""):
        _TODOS_DB.pop(id, None)
        await self._emit_invalidation()
        return None


class _SecretRpcAction(ActionView):
    permission_classes = (IsAuthenticated,)

    async def action(self, request, payload):
        return {"user": request.user.email, "payload": payload}


class _PublicHomePage(PageView):
    permission_classes = (AllowAny,)
    component = "HomePage"

    async def get_props(self, request, **kwargs):
        return {"heading": "Welcome <home>", "count": 7}

    async def get_head(self, request, props):
        return HeadMeta(
            title='Home </script><script>alert("xss")</script>',
            description='Safe "description" & more',
            canonical="https://example.com/",
            og_image="https://example.com/og.png",
            json_ld={"@type": "WebPage", "name": "</script>"},
            extra_meta=[{"name": "robots", "content": "index,follow"}],
        )


class _ProtectedPage(PageView):
    component = "DashboardPage"


class _CounterLive(LiveView):
    permission_classes = (AllowAny,)
    mode = "html"

    async def mount(self, socket, params):
        socket.assign(count=int(params.get("start", 0)), items=["Alpha", "Beta"])

    async def handle_event(self, event, payload, socket):
        if event == "inc":
            socket.assign(count=socket.assigns["count"] + int(payload.get("by", 1)))
            socket.push_event("toast", {"msg": "incremented"})
        elif event == "stream":
            socket.stream_chunk("ai", "Hello ", done=False)
            socket.stream_chunk("ai", "World", done=True)

    def render(self, assigns):
        items_html = "".join(
            f'<li data-key="{idx}">{self.escape(item)}</li>'
            for idx, item in enumerate(assigns["items"])
        )
        return (
            f'<div id="counter">'
            f'<span data-key="count">{assigns["count"]}</span>'
            f'<ul data-key="list">{items_html}</ul>'
            f"</div>"
        )


class _VueCounterLive(LiveView):
    permission_classes = (AllowAny,)
    mode = "vue"
    component = "VueCounter"

    async def mount(self, socket, params):
        socket.assign(count=0, nested={"active": True})

    async def handle_event(self, event, payload, socket):
        if event == "inc":
            socket.assign(
                count=socket.assigns["count"] + 1,
                nested={"active": False, "note": "updated"},
            )


class _SecretLive(LiveView):
    async def mount(self, socket, params):
        socket.assign(secret="top")

    def render(self, assigns):
        return f"<div>{assigns['secret']}</div>"


def _attach_test_user(app: CraploadApp, user: User) -> None:
    async def inject_user(request, call_next):
        if request.headers.get("x-test-user"):
            request.user = user
        return await call_next(request)

    app.middleware.insert(0, inject_user)


async def test_ws_codec_origin_validation_and_pubsub_bridges() -> None:
    # 1. wsproto RFC 6455 codec round-trip
    client_codec = WSProtoCodec("client")
    server_codec = WSProtoCodec("server")
    req_bytes = client_codec.request_handshake(host="localhost", target="/ws")
    events = server_codec.feed(req_bytes)
    assert events and events[0].target == "/ws"
    acc_bytes = server_codec.accept_handshake()
    client_codec.feed(acc_bytes)
    frame_bytes = client_codec.encode_text('{"type":"ping"}')
    msg_events = server_codec.feed(frame_bytes)
    assert msg_events[0].data == '{"type":"ping"}'

    # 2. ChannelHub gauge + Redis & Postgres bridges
    default_registry.reset()
    hub = ChannelHub()
    q1: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    await hub.subscribe("room:1", q1)
    assert "ws_active_connections 1" in default_registry.render_prometheus()

    class _FakeRedis:
        def __init__(self) -> None:
            self.published: list[tuple[str, Any]] = []

        async def publish(self, channel: str, message: str | bytes) -> int:
            self.published.append((channel, message))
            return 1

        async def subscribe(self, *channels: str):
            yield (
                "room:1",
                json.dumps(
                    {"_hub_id": "remote-worker", "event": "chat", "payload": {"text": "hi"}}
                ),
            )
            await asyncio.sleep(0.05)

    fake_redis = _FakeRedis()
    hub.bind_redis(fake_redis, ["room:1"])  # type: ignore[arg-type]
    await hub.broadcast("room:1", "local", {"n": 1})
    assert fake_redis.published
    m1 = await asyncio.wait_for(q1.get(), timeout=1.0)
    m2 = await asyncio.wait_for(q1.get(), timeout=1.0)
    assert {m1["type"], m2["type"]} == {"local", "chat"}

    class _FakeDB:
        async def listen(self, channel: str):
            yield json.dumps({"tags": ["todos"]})
            await asyncio.sleep(0.05)

    q_tag: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    await hub.subscribe("todos", q_tag)
    hub.bind_postgres(_FakeDB(), "crapload_events")  # type: ignore[arg-type]
    inv = await asyncio.wait_for(q_tag.get(), timeout=1.0)
    assert inv["type"] == "invalidate"
    assert inv["tags"] == ["todos"]

    await hub.unsubscribe_all(q1)
    await hub.unsubscribe_all(q_tag)
    await hub.close()
    assert "ws_active_connections 0" in default_registry.render_prometheus()

    # 3. Staging/Prod Origin enforcement on /ws
    prod_settings = Settings(
        environment="production",
        debug=False,
        domain="app.example.com",
        secret_key="x" * 64,
        allowed_hosts=["app.example.com"],
        trusted_origins=["https://app.example.com"],
    )
    prod_app = CraploadApp(settings=prod_settings)
    async with TestClient(prod_app, base_url="https://app.example.com") as client:
        with pytest.raises(WebSocketDisconnect):
            async with client.websocket("/ws", headers={"Origin": "https://evil.example.com"}):
                pass
        with pytest.raises(WebSocketDisconnect):
            async with client.websocket("/ws", cookies={"sessionid": "abc"}):
                pass
        async with client.websocket("/ws", headers={"Origin": "https://app.example.com"}) as ws:
            await ws.send_json({"type": "ping", "ts": 42})
            pong = await ws.receive_json()
            assert pong == {"type": "pong", "ts": 42}


async def test_presence_rpc_invalidation_and_ts_codegen() -> None:
    _TODOS_DB.clear()
    router = Router()
    router.add(path("/api/todos", _TodoResource.as_view(), name="todos-list"))
    router.add(path("/api/todos/<str:id>", _TodoResource.as_view(), name="todos-detail"))
    router.add(path("/api/secret-action", _SecretRpcAction.as_view(), name="secret-action"))

    ts_code = generate_backend_ts(router)
    assert "export interface _TodoIn" in ts_code
    assert "export interface _TodoOut" in ts_code
    assert "meta?: Record<string, string> | null;" in ts_code
    assert "labels?: string[];" in ts_code
    assert "export function createBackend(client: BackendClient)" in ts_code
    assert "todos:" in ts_code
    assert 'tags: ["todos"] as const' in ts_code

    app = CraploadApp(
        settings=Settings(environment="development", allowed_hosts=["localhost"]), router=router
    )
    user = User(email="ada@example.com")
    _attach_test_user(app, user)

    # Presence unit check
    tracker = PresenceTracker(app.ws_hub)
    q_pres: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    await app.ws_hub.subscribe("doc:1", q_pres)
    await tracker.join("doc:1", "c1", {"name": "Ada"})
    assert (await q_pres.get())["type"] == "presence:join"
    await tracker.update("doc:1", "c1", {"typing": True})
    sync_msg = await q_pres.get()
    assert sync_msg["type"] == "presence:sync"
    assert tracker.list("doc:1")[0]["meta"] == {"name": "Ada", "typing": True}
    await tracker.leave("doc:1", "c1")
    assert (await q_pres.get())["type"] == "presence:leave"
    await app.ws_hub.unsubscribe_all(q_pres)

    async with TestClient(app) as client:
        # HTTP /_crapload/rpc enforces CSRF when no Bearer/CSRF token is present (403)
        no_csrf = await client.post("/_crapload/rpc", json={"id": "r0", "target": "secret-action"})
        assert no_csrf.status_code == 403

        # HTTP /_crapload/rpc respects target CBV permissions (401 when unauthenticated)
        unauth = await client.post(
            "/_crapload/rpc",
            json={"id": "r0", "target": "secret-action"},
            headers={"Authorization": "Bearer anon"},
        )
        assert unauth.status_code == 401
        assert unauth.json()["ok"] is False

        auth_res = await client.post(
            "/_crapload/rpc",
            json={"id": "r1", "target": "secret-action", "payload": {"x": 1}},
            headers={"x-test-user": "1", "Authorization": "Bearer ok"},
        )
        assert auth_res.status_code == 200
        assert auth_res.json()["data"]["user"] == "ada@example.com"

        # WS RPC + live tag invalidation + idempotency + validation + throttling
        async with client.websocket("/ws") as ws_sub, client.websocket("/ws") as ws_rpc:
            await ws_sub.send_json({"type": "sub", "channel": "todos"})
            await ws_sub.send_json(
                {"type": "presence:join", "channel": "room", "meta": {"user": "ada"}}
            )
            p_join = await ws_sub.receive_json()
            assert p_join["type"] == "presence:join"

            # Validation error via WS RPC -> 422
            await ws_rpc.send_json(
                {"id": "bad", "type": "rpc", "target": "todos.create", "payload": {"done": True}}
            )
            bad_resp = await ws_rpc.receive_json()
            assert bad_resp["type"] == "rpc:result"
            assert bad_resp["ok"] is False
            assert bad_resp["status"] == 422

            # Create via WS RPC -> 201 + auto invalidate_tags("todos")
            await ws_rpc.send_json(
                {
                    "id": "c1",
                    "type": "rpc",
                    "target": "todos.create",
                    "payload": {"title": "Write tests", "priority": 2},
                    "headers": {"Idempotency-Key": "todo-idem-1"},
                }
            )
            create_resp = await ws_rpc.receive_json()
            assert create_resp["ok"] is True
            assert create_resp["status"] == 201
            assert create_resp["data"]["title"] == "Write tests"

            inv_msg = await ws_sub.receive_json()
            assert inv_msg["type"] == "invalidate"
            assert "todos" in inv_msg["tags"]

            # List via WS RPC
            await ws_rpc.send_json(
                {"id": "l1", "type": "rpc", "target": "/api/todos", "method": "GET"}
            )
            list_resp = await ws_rpc.receive_json()
            assert list_resp["ok"] is True
            assert list_resp["data"]["total"] == 1

            # Explicit invalidate_tags helper
            await invalidate_tags("todos", hub=app.ws_hub)
            inv2 = await ws_sub.receive_json()
            assert inv2["type"] == "invalidate"

            # 4th throttled call -> 429
            await ws_rpc.send_json({"id": "l2", "type": "rpc", "target": "todos.list"})
            throttled = await ws_rpc.receive_json()
            assert throttled["ok"] is False
            assert throttled["status"] == 429


async def test_inertia_pageview_head_escaping_and_bun_ssr() -> None:
    class _SSRHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
            resp_body = json.dumps(
                {
                    "html": f"<main>{data['component']}:{data['props']['count']}</main>",
                    "head": '<meta name="ssr-rendered" content="true">',
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp_body)))
            self.end_headers()
            self.wfile.write(resp_body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), _SSRHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        router = Router()
        router.add(path("/", _PublicHomePage.as_view(), name="home"))
        router.add(path("/dashboard", _ProtectedPage.as_view(), name="dashboard"))

        settings = Settings(
            environment="development",
            allowed_hosts=["localhost"],
            ssr_enabled=True,
            ssr_url=f"http://127.0.0.1:{port}/render",
        )
        app = CraploadApp(settings=settings, router=router)

        async with TestClient(app) as client:
            # Protected PageView defaults to IsAuthenticated -> 401
            assert (await client.get("/dashboard")).status_code == 401

            # Partial SPA nav header -> JSON payload
            nav_res = await client.get("/", headers={"X-Crapload-Nav": "1"})
            assert nav_res.status_code == 200
            assert nav_res.headers.get("x-crapload-page") == "1"
            assert nav_res.headers.get("vary") == "X-Crapload-Nav"
            assert nav_res.json()["component"] == "HomePage"

            # Full SSR HTML response with XSS escaping and CSP nonce
            html_res = await client.get("/")
            assert html_res.status_code == 200
            assert "viewport-fit=cover" in html_res.text
            assert '<div id="app"><main>HomePage:7</main></div>' in html_res.text
            assert '<meta name="ssr-rendered" content="true">' in html_res.text
            assert '<script id="__crapload_page__" type="application/json" nonce="' in html_res.text
            assert "<script>alert" not in html_res.text
            assert "</script><script>" not in html_res.text
            assert "\\u003c/script\\u003e" in html_res.text

        # Graceful fallback when SSR server is unreachable
        offline_ssr = BunSSRClient(url="http://127.0.0.1:1/unreachable", enabled=True, timeout=0.2)
        assert await offline_ssr.render({"component": "HomePage"}) is None
    finally:
        server.shutdown()
        server.server_close()


async def test_live_diff_escaping_and_liveview_actors() -> None:
    # HTML escaping and safe_html
    assert escape_html("<script>x</script>") == "&lt;script&gt;x&lt;/script&gt;"
    assert escape_html(safe_html("<b>ok</b>")) == "<b>ok</b>"
    formatted = html_format("<div>{raw}|{trusted}</div>", raw="<a>", trusted=safe_html("<i>y</i>"))
    assert formatted == "<div>&lt;a&gt;|<i>y</i></div>"

    # Keyed HTML diff
    old_h = '<ul><li data-key="1">One</li><li data-key="2">Two</li></ul>'
    new_h = (
        '<ul><li data-key="2">Two!</li><li data-key="1">One</li><li data-key="3">Three</li></ul>'
    )
    diff = compute_html_diff(old_h, new_h)
    assert diff["mode"] == "keyed"
    ops_by_type = {op["op"]: op for op in diff["ops"]}
    assert ops_by_type["update"]["key"] == "2"
    assert ops_by_type["insert"]["key"] == "3"
    assert ops_by_type["reorder"]["order"] == ["2", "1", "3"]

    # RFC 6902 JSON Patch
    patch = compute_json_patch(
        {"a": 1, "b": {"x": 10}, "drop": True}, {"a": 2, "b": {"x": 10, "y": 20}}
    )
    assert {"op": "remove", "path": "/drop"} in patch
    assert {"op": "replace", "path": "/a", "value": 2} in patch
    assert {"op": "add", "path": "/b/y", "value": 20} in patch

    # LiveView actor lifecycle over /ws
    metrics = MetricsRegistry()
    app = CraploadApp(
        settings=Settings(environment="development", allowed_hosts=["localhost"]),
        metrics=metrics,
    )
    app.add_live_view("counter", _CounterLive)
    app.add_live_view("vue_counter", _VueCounterLive)
    app.add_live_view("secret", _SecretLive)

    async with TestClient(app) as client, client.websocket("/ws") as ws:
        # Protected LiveView denies unauthenticated mount
        await ws.send_json({"type": "live:mount", "view_id": "v-sec", "name": "secret"})
        sec_err = await ws.receive_json()
        assert sec_err["type"] == "live:error"
        assert sec_err["status"] == 401

        # HTML LiveView mount + event + patch + push_event + stream_chunk
        await ws.send_json(
            {"type": "live:mount", "view_id": "v1", "name": "counter", "params": {"start": 5}}
        )
        mounted = await ws.receive_json()
        assert mounted["type"] == "live:mount"
        assert mounted["mode"] == "html"
        assert '<span data-key="count">5</span>' in mounted["html"]
        assert "liveview_active_actors 1" in metrics.render_prometheus()

        await ws.send_json(
            {"type": "live:event", "view_id": "v1", "event": "inc", "payload": {"by": 3}}
        )
        patched = await ws.receive_json()
        assert patched["type"] == "live:patch"
        assert patched["diff"]["mode"] == "keyed"
        pushed = await ws.receive_json()
        assert pushed == {
            "type": "live:event",
            "view_id": "v1",
            "event": "toast",
            "payload": {"msg": "incremented"},
        }

        await ws.send_json({"type": "live:event", "view_id": "v1", "event": "stream"})
        c1 = await ws.receive_json()
        c2 = await ws.receive_json()
        assert c1["type"] == "live:stream" and c1["chunk"] == "Hello " and c1["done"] is False
        assert c2["type"] == "live:stream" and c2["chunk"] == "World" and c2["done"] is True

        # LiveVue reactive props diffing
        await ws.send_json({"type": "live:mount", "view_id": "v2", "name": "vue_counter"})
        vue_mount = await ws.receive_json()
        assert vue_mount["mode"] == "vue"
        assert vue_mount["props"] == {"count": 0, "nested": {"active": True}}
        assert "liveview_active_actors 2" in metrics.render_prometheus()

        await ws.send_json({"type": "live:event", "view_id": "v2", "event": "inc"})
        vue_patch = await ws.receive_json()
        assert vue_patch["type"] == "live:props"
        assert {"op": "replace", "path": "/count", "value": 1} in vue_patch["ops"]
        assert {"op": "add", "path": "/nested/note", "value": "updated"} in vue_patch["ops"]

        await ws.send_json({"type": "live:unmount", "view_id": "v1"})
        await ws.send_json({"type": "live:unmount", "view_id": "v2"})
        await asyncio.sleep(0.05)
        assert "liveview_active_actors 0" in metrics.render_prometheus()
