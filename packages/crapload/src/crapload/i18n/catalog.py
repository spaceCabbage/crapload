"""Pure-stdlib i18n translation catalog, Accept-Language negotiation, RTL support, and middleware."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from crapload.http.middleware import CallNext
    from crapload.http.request import Request
    from crapload.http.response import Response

RTL_LOCALES = frozenset({"he", "ar", "fa", "ur"})


def _normalize_locale(locale: str) -> str:
    return locale.strip().replace("_", "-")


def _base_locale(locale: str) -> str:
    return _normalize_locale(locale).split("-", 1)[0].lower()


def is_rtl(locale: str) -> bool:
    """Return True if ``locale`` (or its base language subtag) uses right-to-left script."""
    if not locale:
        return False
    return _base_locale(locale) in RTL_LOCALES


def negotiate_locale(
    accept_language: str | None,
    supported: Sequence[str],
    default: str = "en",
) -> str:
    """Negotiate the best matching locale from an ``Accept-Language`` header."""
    supported_list = [_normalize_locale(s) for s in supported if s and s.strip()]
    if not supported_list:
        return _normalize_locale(default) or "en"

    fallback = _normalize_locale(default)
    if fallback not in supported_list:
        # Try case-insensitive match for default in supported_list
        matched_default = next(
            (s for s in supported_list if s.lower() == fallback.lower()),
            None,
        )
        fallback = matched_default or supported_list[0]

    if not accept_language or not accept_language.strip():
        return fallback

    candidates: list[tuple[float, int, str]] = []
    for idx, raw_part in enumerate(accept_language.split(",")):
        part = raw_part.strip()
        if not part:
            continue
        tag, *params = [p.strip() for p in part.split(";")]
        if not tag or tag == "*":
            continue
        q = 1.0
        for param in params:
            if param.lower().startswith("q="):
                try:
                    q = float(param[2:].strip())
                except ValueError:
                    q = 0.0
        if q > 0:
            candidates.append((q, -idx, _normalize_locale(tag)))

    candidates.sort(reverse=True)
    exact_map = {s.lower(): s for s in supported_list}
    base_map: dict[str, str] = {}
    for s in supported_list:
        base_map.setdefault(_base_locale(s), s)

    for _q, _neg_idx, tag in candidates:
        lower = tag.lower()
        if lower in exact_map:
            return exact_map[lower]
        base = _base_locale(tag)
        if base in base_map:
            return base_map[base]

    return fallback


def _flatten_dict(data: Mapping[str, Any], prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for key, val in data.items():
        full_key = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(val, Mapping):
            out.update(_flatten_dict(val, full_key))
        else:
            out[full_key] = str(val)
    return out


class I18nCatalog:
    """In-memory and JSON-backed translation catalog with locale negotiation and RTL helpers."""

    def __init__(self, initial: Mapping[str, Mapping[str, Any]] | None = None) -> None:
        self._catalogs: dict[str, dict[str, str]] = {}
        if initial:
            for locale, messages in initial.items():
                self.register(locale, messages)

    def register(self, locale: str, messages: Mapping[str, Any]) -> None:
        """Register or merge translation messages for ``locale``."""
        norm = _normalize_locale(locale).lower()
        bucket = self._catalogs.setdefault(norm, {})
        bucket.update(_flatten_dict(messages))

    def load_json(self, locale: str, path: Path | str) -> None:
        """Load translations for ``locale`` from a JSON file."""
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, Mapping):
            raise ValueError(f"Translation file {path} must contain a JSON object")
        self.register(locale, raw)

    def load_directory(self, directory: Path | str) -> None:
        """Load all ``<locale>.json`` translation files from ``directory``."""
        root = Path(directory)
        if not root.is_dir():
            return
        for file_path in sorted(root.glob("*.json")):
            self.load_json(file_path.stem, file_path)

    @staticmethod
    def negotiate_locale(
        accept_language: str | None,
        supported: Sequence[str],
        default: str = "en",
    ) -> str:
        """Negotiate the best matching locale from ``Accept-Language``."""
        return negotiate_locale(accept_language, supported, default=default)

    @staticmethod
    def is_rtl(locale: str) -> bool:
        """Return True if ``locale`` is an RTL language."""
        return is_rtl(locale)

    def t(self, locale: str, key: str, **params: Any) -> str:
        """Translate ``key`` for ``locale`` with optional ``str.format`` interpolation."""
        norm = _normalize_locale(locale).lower()
        base = _base_locale(locale)

        template: str | None = None
        for candidate in (norm, base, "en"):
            bucket = self._catalogs.get(candidate)
            if bucket is not None and key in bucket:
                template = bucket[key]
                break

        if template is None:
            template = key

        if params:
            try:
                return template.format(**params)
            except (KeyError, ValueError):
                return template
        return template


class I18nMiddleware:
    """Negotiate request locale and populate ``request.state['locale']`` and ``request.state['dir']``."""

    def __init__(
        self,
        catalog: I18nCatalog | None = None,
        *,
        cookie_name: str = "crapload_locale",
        query_param: str = "lang",
    ) -> None:
        self.catalog = catalog or I18nCatalog()
        self.cookie_name = cookie_name
        self.query_param = query_param

    async def __call__(self, request: Request, call_next: CallNext) -> Response:
        settings = request.app.settings if request.app is not None else None
        default_locale = settings.default_locale if settings is not None else "en"
        supported = (
            list(settings.supported_locales)
            if settings is not None and settings.supported_locales
            else [default_locale]
        )
        supported_lower = {_normalize_locale(s).lower(): _normalize_locale(s) for s in supported}

        chosen: str | None = None
        query_lang = _normalize_locale(request.query_params.get(self.query_param, ""))
        if query_lang and query_lang.lower() in supported_lower:
            chosen = supported_lower[query_lang.lower()]

        if chosen is None:
            cookie_lang = _normalize_locale(request.get_cookie(self.cookie_name, "") or "")
            if cookie_lang and cookie_lang.lower() in supported_lower:
                chosen = supported_lower[cookie_lang.lower()]

        if chosen is None:
            accept_lang = request.headers.get("accept-language")
            chosen = self.catalog.negotiate_locale(accept_lang, supported, default=default_locale)

        request.state["locale"] = chosen
        request.state["dir"] = "rtl" if is_rtl(chosen) else "ltr"
        request.state["i18n"] = self.catalog
        return await call_next(request)


__all__ = [
    "I18nCatalog",
    "I18nMiddleware",
    "RTL_LOCALES",
    "is_rtl",
    "negotiate_locale",
]
