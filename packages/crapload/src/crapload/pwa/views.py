"""PWA Web App Manifest and Service Worker class-based views."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from crapload.cbv import AllowAny, APIView
from crapload.config import Settings
from crapload.http.response import JSONResponse, Response

if TYPE_CHECKING:
    from crapload.http.request import Request

_DEFAULT_ICONS: list[dict[str, str]] = [
    {
        "src": "/icons/icon-192.png",
        "sizes": "192x192",
        "type": "image/png",
        "purpose": "any maskable",
    },
    {
        "src": "/icons/icon-512.png",
        "sizes": "512x512",
        "type": "image/png",
        "purpose": "any maskable",
    },
]


class ManifestView(APIView):
    """Serve a valid W3C Web App Manifest at ``/manifest.webmanifest``."""

    permission_classes = (AllowAny,)
    name: str | None = None
    short_name: str | None = None
    description: str = ""
    start_url: str = "/"
    scope: str = "/"
    display: str = "standalone"
    viewport: str = "width=device-width, initial-scale=1, viewport-fit=cover"
    theme_color: str = "#0f172a"
    background_color: str = "#ffffff"
    icons: list[dict[str, str]] = _DEFAULT_ICONS

    async def get(self, request: Request, **kwargs: Any) -> Response:
        settings = request.app.settings if request.app is not None else Settings()
        app_name = self.name or settings.project_name or "crapload"
        short = self.short_name or app_name[:12]
        locale = str(request.state.get("locale") or settings.default_locale or "en")
        text_dir = str(request.state.get("dir") or "ltr")

        manifest: dict[str, Any] = {
            "name": app_name,
            "short_name": short,
            "description": self.description,
            "start_url": self.start_url,
            "scope": self.scope,
            "display": self.display,
            "viewport": self.viewport,
            "theme_color": self.theme_color,
            "background_color": self.background_color,
            "lang": locale,
            "dir": text_dir,
            "icons": list(self.icons),
        }
        return JSONResponse(
            manifest,
            media_type="application/manifest+json; charset=utf-8",
            headers={"Cache-Control": "public, max-age=3600"},
        )


class ServiceWorkerView(APIView):
    """Serve a stale-while-revalidate Service Worker with offline fallback and push handlers."""

    permission_classes = (AllowAny,)
    cache_name: str = "crapload-sw-v1"
    offline_url: str = "/offline"
    precache_urls: tuple[str, ...] = ("/", "/manifest.webmanifest")

    def render_script(self) -> str:
        """Render the Service Worker JavaScript source."""
        precache_json = json.dumps(list(self.precache_urls))
        cache_name_json = json.dumps(self.cache_name)
        offline_json = json.dumps(self.offline_url)
        return f"""const CACHE_NAME = {cache_name_json};
const OFFLINE_URL = {offline_json};
const PRECACHE_URLS = {precache_json};

self.addEventListener("install", (event) => {{
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(PRECACHE_URLS)).catch(() => undefined)
  );
  self.skipWaiting();
}});

self.addEventListener("activate", (event) => {{
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
}});

self.addEventListener("fetch", (event) => {{
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/ws") || url.pathname.startsWith("/_crapload/")) {{
    return;
  }}

  // Stale-while-revalidate for assets & offline fallback for navigations
  event.respondWith(
    caches.open(CACHE_NAME).then(async (cache) => {{
      const cached = await cache.match(req);
      const networkPromise = fetch(req)
        .then((res) => {{
          if (res && res.status === 200 && res.type === "basic") {{
            cache.put(req, res.clone());
          }}
          return res;
        }})
        .catch(async () => {{
          if (cached) return cached;
          if (req.mode === "navigate") {{
            const offline = await cache.match(OFFLINE_URL);
            if (offline) return offline;
          }}
          return new Response("Offline", {{ status: 503, headers: {{ "Content-Type": "text/plain" }} }});
        }});
      return cached || networkPromise;
    }})
  );
}});

self.addEventListener("push", (event) => {{
  let data = {{ title: "Notification", body: "", url: "/" }};
  if (event.data) {{
    try {{
      data = Object.assign(data, event.data.json());
    }} catch (_err) {{
      data.body = event.data.text();
    }}
  }}
  event.waitUntil(
    self.registration.showNotification(data.title || "Notification", {{
      body: data.body || "",
      icon: data.icon || "/icons/icon-192.png",
      data: {{ url: data.url || "/" }},
    }})
  );
}});

self.addEventListener("notificationclick", (event) => {{
  event.notification.close();
  const targetUrl = (event.notification.data && event.notification.data.url) || "/";
  event.waitUntil(
    self.clients.matchAll({{ type: "window", includeUncontrolled: true }}).then((clients) => {{
      for (const client of clients) {{
        if ("focus" in client && client.url.includes(targetUrl)) {{
          return client.focus();
        }}
      }}
      if (self.clients.openWindow) {{
        return self.clients.openWindow(targetUrl);
      }}
      return undefined;
    }})
  );
}});
"""

    async def get(self, request: Request, **kwargs: Any) -> Response:
        return Response(
            self.render_script(),
            media_type="application/javascript; charset=utf-8",
            headers={
                "Cache-Control": "no-cache",
                "Service-Worker-Allowed": "/",
            },
        )


__all__ = ["ManifestView", "ServiceWorkerView"]
