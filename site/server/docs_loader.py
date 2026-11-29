"""Load, parse YAML frontmatter, extract TOC, and index repo docs/*.md files."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)
_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_SLUG_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def default_docs_dir() -> Path:
    """Resolve the repository root ``docs/`` directory."""
    return Path(__file__).resolve().parents[2] / "docs"


def slugify_heading(text: str) -> str:
    """Convert a Markdown heading into a stable URL anchor slug."""
    cleaned = re.sub(r"`([^`]+)`", r"\1", text)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = _SLUG_NON_ALNUM_RE.sub("-", cleaned.strip().lower()).strip("-")
    return cleaned or "section"


@dataclass(frozen=True, slots=True)
class TocEntry:
    """Single heading entry in a documentation page's table of contents."""

    level: int
    title: str
    slug: str


@dataclass(frozen=True, slots=True)
class DocPage:
    """Parsed documentation Markdown document with frontmatter and TOC."""

    slug: str
    title: str
    description: str
    category: str
    order: int
    body_markdown: str
    raw_markdown: str
    toc: tuple[TocEntry, ...]
    source_path: Path


def _parse_frontmatter(raw_text: str) -> tuple[dict[str, str], str]:
    match = _FRONTMATTER_RE.match(raw_text)
    if not match:
        return {}, raw_text
    meta: dict[str, str] = {}
    for line in match.group(1).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        key, value = stripped.split(":", 1)
        clean_val = value.strip()
        if len(clean_val) >= 2 and (
            (clean_val[0] == '"' and clean_val[-1] == '"')
            or (clean_val[0] == "'" and clean_val[-1] == "'")
        ):
            clean_val = clean_val[1:-1]
        meta[key.strip().lower()] = clean_val
    return meta, raw_text[match.end() :]


def _extract_toc(markdown_body: str) -> tuple[TocEntry, ...]:
    # Strip fenced code blocks so comments like `# shell` aren't treated as headings.
    stripped_body = _FENCED_CODE_RE.sub("", markdown_body)
    seen_slugs: dict[str, int] = {}
    entries: list[TocEntry] = []
    for match in _HEADING_RE.finditer(stripped_body):
        level = len(match.group(1))
        if level == 1:
            continue
        raw_title = re.sub(r"\s+#+\s*$", "", match.group(2).strip())
        plain_title = re.sub(r"`([^`]+)`", r"\1", raw_title)
        plain_title = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", plain_title)
        base_slug = slugify_heading(plain_title)
        count = seen_slugs.get(base_slug, 0)
        seen_slugs[base_slug] = count + 1
        final_slug = base_slug if count == 0 else f"{base_slug}-{count}"
        entries.append(TocEntry(level=level, title=plain_title, slug=final_slug))
    return tuple(entries)


def load_docs(docs_dir: Path | None = None) -> list[DocPage]:
    """Load and sort all ``*.md`` documentation pages from ``docs_dir``."""
    target_dir = docs_dir or default_docs_dir()
    if not target_dir.is_dir():
        return []

    pages: list[DocPage] = []
    for md_path in sorted(target_dir.glob("*.md")):
        raw = md_path.read_text(encoding="utf-8")
        meta, body = _parse_frontmatter(raw)
        slug = meta.get("slug") or md_path.stem.lower().replace("_", "-")
        title = meta.get("title") or md_path.stem.replace("_", " ").title()
        description = meta.get("description") or ""
        category = meta.get("category") or "Documentation"
        try:
            order = int(meta.get("order", "99"))
        except ValueError:
            order = 99
        toc = _extract_toc(body)
        pages.append(
            DocPage(
                slug=slug,
                title=title,
                description=description,
                category=category,
                order=order,
                body_markdown=body.strip() + "\n",
                raw_markdown=raw,
                toc=toc,
                source_path=md_path,
            )
        )

    pages.sort(key=lambda page: (page.order, page.title.lower()))
    return pages


def get_doc_by_slug(slug: str, docs_dir: Path | None = None) -> DocPage | None:
    """Lookup a parsed documentation page by its normalized ``slug``."""
    normalized = slug.strip().lower().removesuffix(".md")
    for page in load_docs(docs_dir):
        if page.slug.lower() == normalized:
            return page
    return None


def search_docs(query: str, docs_dir: Path | None = None) -> list[DocPage]:
    """Case-insensitive substring search across doc titles, descriptions, and bodies."""
    needle = query.strip().lower()
    docs = load_docs(docs_dir)
    if not needle:
        return docs
    matched: list[DocPage] = []
    for page in docs:
        haystack = (
            f"{page.title}\n{page.description}\n{page.category}\n{page.body_markdown}".lower()
        )
        if needle in haystack:
            matched.append(page)
    return matched
