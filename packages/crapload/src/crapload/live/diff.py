"""Safe HTML escaping, minimal keyed DOM/HTML diff engine, and RFC 6902 JSON Patch."""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

_VOID_ELEMENTS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)


class SafeHTML(str):
    """String subclass marking pre-sanitized HTML that should not be escaped again."""


def safe_html(value: str) -> SafeHTML:
    """Mark ``value`` as safe HTML exempt from default escaping."""
    return SafeHTML(value)


def escape_html(value: Any) -> str:
    """Escape ``value`` for HTML output unless explicitly marked with ``safe_html()``."""
    if isinstance(value, SafeHTML):
        return str(value)
    return html.escape(str(value), quote=True)


def html_format(template: str, **values: Any) -> SafeHTML:
    """Format an HTML template string, escaping all non-``SafeHTML`` arguments."""
    escaped = {key: escape_html(val) for key, val in values.items()}
    return SafeHTML(template.format(**escaped))


@dataclass(slots=True)
class _ParsedNode:
    tag: str | None
    attrs: dict[str, str] = field(default_factory=dict)
    key: str | None = None
    start_offset: int = 0
    end_offset: int = 0
    open_tag_end: int = 0
    children: list[_ParsedNode] = field(default_factory=list)


class _DOMTreeParser(HTMLParser):
    """Lightweight stdlib HTML parser tracking source byte/char offsets for keyed nodes."""

    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=False)
        self.source = source
        self.line_offsets = self._compute_line_offsets(source)
        self.root_children: list[_ParsedNode] = []
        self._stack: list[_ParsedNode] = []

    @staticmethod
    def _compute_line_offsets(source: str) -> list[int]:
        offsets = [0]
        for idx, ch in enumerate(source):
            if ch == "\n":
                offsets.append(idx + 1)
        return offsets

    def _abs_offset(self) -> int:
        line, col = self.getpos()
        base = (
            self.line_offsets[line - 1] if 0 < line <= len(self.line_offsets) else len(self.source)
        )
        return base + col

    def _append_node(self, node: _ParsedNode) -> None:
        if self._stack:
            self._stack[-1].children.append(node)
        else:
            self.root_children.append(node)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        start = self._abs_offset()
        raw_start = self.get_starttag_text() or ""
        end_open = start + len(raw_start)
        attr_dict = {k: (v if v is not None else "") for k, v in attrs}
        key = attr_dict.get("data-key") or attr_dict.get("id")
        node = _ParsedNode(
            tag=tag.lower(),
            attrs=attr_dict,
            key=key,
            start_offset=start,
            open_tag_end=end_open,
            end_offset=end_open,
        )
        self._append_node(node)
        if tag.lower() not in _VOID_ELEMENTS:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        start = self._abs_offset()
        raw_start = self.get_starttag_text() or ""
        end = start + len(raw_start)
        attr_dict = {k: (v if v is not None else "") for k, v in attrs}
        key = attr_dict.get("data-key") or attr_dict.get("id")
        node = _ParsedNode(
            tag=tag.lower(),
            attrs=attr_dict,
            key=key,
            start_offset=start,
            open_tag_end=end,
            end_offset=end,
        )
        self._append_node(node)

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in _VOID_ELEMENTS:
            return
        start = self._abs_offset()
        close_idx = self.source.find(">", start)
        end = (close_idx + 1) if close_idx != -1 else len(self.source)
        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx].tag == lower:
                popped = self._stack[idx]
                del self._stack[idx:]
                popped.end_offset = end
                break


def _parse_dom(source: str) -> list[_ParsedNode]:
    parser = _DOMTreeParser(source)
    parser.feed(source)
    parser.close()
    return parser.root_children


def _extract_keyed_level(
    old_source: str,
    new_source: str,
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]] | None:
    old_nodes = _parse_dom(old_source)
    new_nodes = _parse_dom(new_source)
    if not old_nodes or not new_nodes:
        return None

    # If wrapped in a single matching outer element, unwrap one level to diff keyed children.
    if (
        len(old_nodes) == 1
        and len(new_nodes) == 1
        and old_nodes[0].tag == new_nodes[0].tag
        and old_nodes[0].attrs == new_nodes[0].attrs
        and old_nodes[0].children
        and new_nodes[0].children
    ):
        old_nodes = old_nodes[0].children
        new_nodes = new_nodes[0].children

    if not all(n.key for n in old_nodes) or not all(n.key for n in new_nodes):
        return None

    old_keys = [str(n.key) for n in old_nodes]
    new_keys = [str(n.key) for n in new_nodes]
    if len(set(old_keys)) != len(old_keys) or len(set(new_keys)) != len(new_keys):
        return None

    old_items = [(str(n.key), old_source[n.start_offset : n.end_offset]) for n in old_nodes]
    new_items = [(str(n.key), new_source[n.start_offset : n.end_offset]) for n in new_nodes]
    return old_items, new_items


def compute_html_diff(old_html: str, new_html: str) -> dict[str, Any]:
    """Compute a minimal keyed DOM/HTML diff or full replace patch between two HTML strings."""
    if old_html == new_html:
        return {"mode": "noop", "ops": []}

    if not old_html:
        return {
            "mode": "replace",
            "html": new_html,
            "ops": [{"op": "replace", "html": new_html}],
        }

    keyed = _extract_keyed_level(old_html, new_html)
    if keyed is not None:
        old_items, new_items = keyed
        old_map = dict(old_items)
        new_map = dict(new_items)
        old_order = [k for k, _ in old_items]
        new_order = [k for k, _ in new_items]

        ops: list[dict[str, Any]] = []
        for key in old_order:
            if key not in new_map:
                ops.append({"op": "remove", "key": key})

        for idx, (key, html_chunk) in enumerate(new_items):
            if key not in old_map:
                ops.append({"op": "insert", "key": key, "index": idx, "html": html_chunk})
            elif old_map[key] != html_chunk:
                ops.append({"op": "update", "key": key, "html": html_chunk})

        surviving_old = [k for k in old_order if k in new_map]
        surviving_new = [k for k in new_order if k in old_map]
        if surviving_old != surviving_new:
            ops.append({"op": "reorder", "order": new_order})

        if ops:
            return {"mode": "keyed", "ops": ops}
        return {"mode": "noop", "ops": []}

    return {
        "mode": "replace",
        "html": new_html,
        "ops": [{"op": "replace", "html": new_html}],
    }


def _escape_pointer_token(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def compute_json_patch(
    old_dict: dict[str, Any],
    new_dict: dict[str, Any],
    *,
    prefix: str = "",
) -> list[dict[str, Any]]:
    """Compute RFC 6902 JSON Patch operations (``add``, ``remove``, ``replace``)."""
    ops: list[dict[str, Any]] = []

    for key in old_dict:
        if key not in new_dict:
            ptr = f"{prefix}/{_escape_pointer_token(str(key))}"
            ops.append({"op": "remove", "path": ptr})

    for key, new_val in new_dict.items():
        ptr = f"{prefix}/{_escape_pointer_token(str(key))}"
        if key not in old_dict:
            ops.append({"op": "add", "path": ptr, "value": new_val})
            continue
        old_val = old_dict[key]
        if old_val == new_val:
            continue
        if isinstance(old_val, dict) and isinstance(new_val, dict):
            ops.extend(compute_json_patch(old_val, new_val, prefix=ptr))
        else:
            ops.append({"op": "replace", "path": ptr, "value": new_val})

    return ops


__all__ = [
    "SafeHTML",
    "compute_html_diff",
    "compute_json_patch",
    "escape_html",
    "html_format",
    "safe_html",
]
