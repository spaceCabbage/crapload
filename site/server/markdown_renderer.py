"""Pure-Python stdlib XSS-safe Markdown to semantic HTML renderer."""

from __future__ import annotations

import html
import re

from .docs_loader import slugify_heading

_HEADING_LINE_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE_START_RE = re.compile(r"^```([a-zA-Z0-9_+-]*)\s*$")
_UL_ITEM_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_OL_ITEM_RE = re.compile(r"^(\s*)\d+\.\s+(.*)$")
_HR_RE = re.compile(r"^\s*(?:---+|===+|\*\*\*+)\s*$")
_CALLOUT_RE = re.compile(r"^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$", re.IGNORECASE)

_INLINE_TOKEN_RE = re.compile(
    r"(`[^`]+`)"
    r"|(\[[^\]]+\]\([^)]+\))"
    r"|(\*\*[^*]+\*\*)"
    r"|(~~[^~]+~~)"
    r"|(\*[^*]+\*)"
)

_SAFE_LINK_PREFIXES = ("http://", "https://", "/", "#", "mailto:")


def _is_safe_url(url: str) -> bool:
    stripped = url.strip().lower()
    return stripped.startswith(_SAFE_LINK_PREFIXES)


def render_inline(text: str) -> str:
    """Render inline Markdown formatting with strict HTML escaping."""
    out: list[str] = []
    pos = 0
    for match in _INLINE_TOKEN_RE.finditer(text):
        start, end = match.span()
        if start > pos:
            out.append(html.escape(text[pos:start]))
        token = match.group(0)
        if token.startswith("`") and token.endswith("`"):
            out.append(f"<code>{html.escape(token[1:-1])}</code>")
        elif token.startswith("["):
            split_idx = token.find("](")
            label = token[1:split_idx]
            href = token[split_idx + 2 : -1].strip()
            safe_label = render_inline(label)
            if _is_safe_url(href):
                safe_href = html.escape(href, quote=True)
                rel = (
                    ' target="_blank" rel="noopener noreferrer"' if href.startswith("http") else ""
                )
                out.append(f'<a href="{safe_href}"{rel}>{safe_label}</a>')
            else:
                out.append(safe_label)
        elif token.startswith("**") and token.endswith("**"):
            out.append(f"<strong>{render_inline(token[2:-2])}</strong>")
        elif token.startswith("~~") and token.endswith("~~"):
            out.append(f"<del>{render_inline(token[2:-2])}</del>")
        elif token.startswith("*") and token.endswith("*"):
            out.append(f"<em>{render_inline(token[1:-1])}</em>")
        pos = end
    if pos < len(text):
        out.append(html.escape(text[pos:]))
    return "".join(out)


def _split_table_row(row: str) -> list[str]:
    trimmed = row.strip()
    if trimmed.startswith("|"):
        trimmed = trimmed[1:]
    if trimmed.endswith("|"):
        trimmed = trimmed[:-1]
    return [cell.strip() for cell in trimmed.split("|")]


def _is_table_separator(row: str) -> bool:
    cells = _split_table_row(row)
    if not cells:
        return False
    return all(bool(re.match(r"^:?-{2,}:?$", cell)) for cell in cells)


def _render_code_block(code: str, lang: str) -> str:
    safe_lang = html.escape(lang.strip().lower() or "text", quote=True)
    safe_code = html.escape(code)
    return (
        '<div class="doc-code-wrap">'
        '<div class="doc-code-head">'
        f'<span class="doc-code-lang">{safe_lang}</span>'
        '<button type="button" class="doc-copy-btn" data-copy-code>Copy</button>'
        "</div>"
        f'<pre class="doc-pre"><code class="language-{safe_lang}">{safe_code}</code></pre>'
        "</div>"
    )


def render_markdown(markdown_text: str) -> str:
    """Convert Markdown text into XSS-safe semantic HTML."""
    lines = markdown_text.splitlines()
    blocks: list[str] = []
    seen_slugs: dict[str, int] = {}
    i = 0
    total = len(lines)

    while i < total:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # Fenced code block
        fence_match = _FENCE_START_RE.match(stripped)
        if fence_match:
            lang = fence_match.group(1)
            i += 1
            code_lines: list[str] = []
            while i < total and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            if i < total:
                i += 1
            blocks.append(_render_code_block("\n".join(code_lines), lang))
            continue

        # Headings
        head_match = _HEADING_LINE_RE.match(line)
        if head_match:
            level = len(head_match.group(1))
            raw_title = re.sub(r"\s+#+\s*$", "", head_match.group(2).strip())
            if level == 1:
                blocks.append(f"<h1>{render_inline(raw_title)}</h1>")
            else:
                base_slug = slugify_heading(raw_title)
                count = seen_slugs.get(base_slug, 0)
                seen_slugs[base_slug] = count + 1
                slug = base_slug if count == 0 else f"{base_slug}-{count}"
                safe_slug = html.escape(slug, quote=True)
                blocks.append(
                    f'<h{level} id="{safe_slug}">'
                    f'<a class="doc-anchor" href="#{safe_slug}" aria-label="Permalink">#</a> '
                    f"{render_inline(raw_title)}</h{level}>"
                )
            i += 1
            continue

        # Horizontal rule
        if _HR_RE.match(line):
            blocks.append("<hr />")
            i += 1
            continue

        # GFM Table
        if "|" in line and i + 1 < total and _is_table_separator(lines[i + 1]):
            headers = _split_table_row(line)
            i += 2
            rows: list[list[str]] = []
            while i < total and "|" in lines[i] and lines[i].strip():
                rows.append(_split_table_row(lines[i]))
                i += 1
            th_html = "".join(f"<th>{render_inline(h)}</th>" for h in headers)
            tr_html = []
            for row in rows:
                padded = row + [""] * max(0, len(headers) - len(row))
                tds = "".join(f"<td>{render_inline(cell)}</td>" for cell in padded[: len(headers)])
                tr_html.append(f"<tr>{tds}</tr>")
            blocks.append(
                '<div class="doc-table-wrap"><table>'
                f"<thead><tr>{th_html}</tr></thead>"
                f"<tbody>{''.join(tr_html)}</tbody>"
                "</table></div>"
            )
            continue

        # Blockquote / GFM Callout
        if stripped.startswith(">"):
            quote_lines: list[str] = []
            while i < total and lines[i].strip().startswith(">"):
                quote_lines.append(lines[i].strip().lstrip(">").lstrip())
                i += 1
            callout_match = _CALLOUT_RE.match(quote_lines[0]) if quote_lines else None
            if callout_match:
                kind = callout_match.group(1).upper()
                first_rest = callout_match.group(2).strip()
                body_lines = ([first_rest] if first_rest else []) + quote_lines[1:]
                body_html = "<br />".join(render_inline(q) for q in body_lines if q)
                blocks.append(
                    f'<div class="doc-callout doc-callout-{kind.lower()}">'
                    f'<div class="doc-callout-title">{html.escape(kind)}</div>'
                    f"<div>{body_html}</div></div>"
                )
            else:
                body_html = " ".join(render_inline(q) for q in quote_lines if q)
                blocks.append(f"<blockquote><p>{body_html}</p></blockquote>")
            continue

        # Unordered list
        if _UL_ITEM_RE.match(line):
            items: list[str] = []
            while i < total:
                m = _UL_ITEM_RE.match(lines[i])
                if not m:
                    break
                items.append(f"<li>{render_inline(m.group(2).strip())}</li>")
                i += 1
            blocks.append(f"<ul>{''.join(items)}</ul>")
            continue

        # Ordered list
        if _OL_ITEM_RE.match(line):
            items = []
            while i < total:
                m = _OL_ITEM_RE.match(lines[i])
                if not m:
                    break
                items.append(f"<li>{render_inline(m.group(2).strip())}</li>")
                i += 1
            blocks.append(f"<ol>{''.join(items)}</ol>")
            continue

        # Paragraph
        para_lines: list[str] = [stripped]
        i += 1
        while i < total:
            nxt = lines[i].strip()
            if (
                not nxt
                or _HEADING_LINE_RE.match(lines[i])
                or _FENCE_START_RE.match(nxt)
                or _HR_RE.match(lines[i])
                or nxt.startswith(">")
                or _UL_ITEM_RE.match(lines[i])
                or _OL_ITEM_RE.match(lines[i])
            ):
                break
            para_lines.append(nxt)
            i += 1
        blocks.append(f"<p>{render_inline(' '.join(para_lines))}</p>")

    return "\n".join(blocks)
