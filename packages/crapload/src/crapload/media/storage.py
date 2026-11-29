"""MediaFile ORM model, MIME magic-byte sniffer, and traversal-safe LocalMediaStorage."""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
from collections.abc import Iterable
from pathlib import Path

from crapload.orm import BaseModel, Field
from crapload.utils.ulid import generate_ulid

DEFAULT_MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB

DEFAULT_ALLOWED_MIME_TYPES: frozenset[str] = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
        "application/pdf",
        "video/mp4",
        "text/plain",
    }
)

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SAFE_EXT_RE = re.compile(r"^\.[A-Za-z0-9]{1,10}$")


class MediaValidationError(ValueError):
    """Raised when uploaded media fails MIME, size, or path safety validation."""


class MediaFile(BaseModel):
    """Persisted metadata record for an uploaded media object."""

    key: str = Field(unique=True, max_length=512, python_type=str)
    filename: str = Field(max_length=255, python_type=str)
    content_type: str = Field(max_length=120, python_type=str)
    size_bytes: int = Field(default=0, python_type=int)
    sha256: str = Field(max_length=64, index=True, python_type=str)
    owner_id: str | None = Field(
        nullable=True, default=None, max_length=26, index=True, python_type=str
    )
    backend: str = Field(max_length=32, default="local", python_type=str)


def detect_mime_type(data: bytes, filename: str = "") -> str:
    """Sniff MIME type from magic bytes (rejecting/flagging SVG and unknown binaries)."""
    if not data:
        return "application/octet-stream"

    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.lstrip().startswith(b"%PDF-"):
        return "application/pdf"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return "video/mp4"

    head_lower = data[:1024].lstrip().lower()
    if head_lower.startswith(b"<svg") or (
        head_lower.startswith(b"<?xml") and b"<svg" in head_lower
    ):
        return "image/svg+xml"
    if filename.strip().lower().endswith(".svg"):
        return "image/svg+xml"

    if b"\x00" not in data:
        try:
            data.decode("utf-8")
            return "text/plain"
        except UnicodeDecodeError:
            pass

    return "application/octet-stream"


def validate_media_upload(
    data: bytes,
    filename: str = "",
    *,
    max_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
    allowed_types: Iterable[str] | None = None,
) -> str:
    """Validate upload byte size and sniffed MIME type, returning the detected MIME type."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise MediaValidationError("Media payload must be bytes")
    raw = bytes(data)
    if len(raw) == 0:
        raise MediaValidationError("Uploaded file is empty")
    if len(raw) > max_bytes:
        raise MediaValidationError(f"Uploaded file exceeds maximum size of {max_bytes} bytes")

    detected = detect_mime_type(raw, filename)
    allowed = (
        frozenset(t.lower() for t in allowed_types)
        if allowed_types is not None
        else DEFAULT_ALLOWED_MIME_TYPES
    )
    if detected == "image/svg+xml" and "image/svg+xml" not in allowed:
        raise MediaValidationError("SVG uploads are rejected by default for security")
    if detected not in allowed:
        raise MediaValidationError(f"Unsupported or disallowed media type: {detected}")
    return detected


def sanitize_filename(filename: str) -> str:
    """Normalize an untrusted filename to a safe basename without path components."""
    base = Path(filename or "file").name.strip()
    cleaned = _SAFE_FILENAME_RE.sub("_", base).strip("._")
    return (cleaned or "file")[:120]


class LocalMediaStorage:
    """Traversal-safe, atomic local filesystem media storage."""

    backend_name = "local"

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()

    def generate_key(self, filename: str = "file", *, prefix: str = "") -> str:
        """Generate a safe ULID-prefixed storage key preserving a clean extension."""
        safe_name = sanitize_filename(filename)
        suffix = Path(safe_name).suffix.lower()
        ext = suffix if _SAFE_EXT_RE.match(suffix) else ""
        uid = generate_ulid()
        clean_prefix = "/".join(
            part for part in prefix.strip("/").split("/") if part and part not in {".", ".."}
        )
        leaf = f"{uid}-{safe_name}" if ext else f"{uid}-{safe_name}"
        return f"{clean_prefix}/{leaf}" if clean_prefix else leaf

    def _resolve_safe_path(self, key: str) -> Path:
        if not isinstance(key, str) or not key or "\x00" in key:
            raise MediaValidationError("Invalid media key")
        if key.startswith(("/", "\\")) or "\\" in key:
            raise MediaValidationError(f"Unsafe media key path: {key!r}")
        parts = [p for p in key.split("/") if p]
        if not parts or any(p in {".", ".."} for p in parts):
            raise MediaValidationError(f"Path traversal detected in media key: {key!r}")

        candidate = (self.root.joinpath(*parts)).resolve()
        if candidate == self.root or not candidate.is_relative_to(self.root):
            raise MediaValidationError(f"Media key escapes storage root: {key!r}")
        return candidate

    def _write_sync(self, key: str, data: bytes) -> str:
        target = self._resolve_safe_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", dir=str(target.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
        return key

    def _read_sync(self, key: str) -> bytes:
        target = self._resolve_safe_path(key)
        if not target.is_file():
            raise FileNotFoundError(f"Media object not found: {key!r}")
        return target.read_bytes()

    def _delete_sync(self, key: str) -> bool:
        target = self._resolve_safe_path(key)
        if not target.exists():
            return False
        if target.is_file():
            target.unlink()
            return True
        return False

    def _exists_sync(self, key: str) -> bool:
        target = self._resolve_safe_path(key)
        return target.is_file()

    async def put_object(self, key: str, data: bytes, *, content_type: str = "") -> str:
        """Atomically write ``data`` to ``key`` inside ``self.root``."""
        return await asyncio.to_thread(self._write_sync, key, bytes(data))

    async def save(self, key: str, data: bytes) -> str:
        """Alias for ``put_object``."""
        return await self.put_object(key, data)

    async def get_object(self, key: str) -> bytes:
        """Read bytes for ``key`` inside ``self.root``."""
        return await asyncio.to_thread(self._read_sync, key)

    async def read(self, key: str) -> bytes:
        """Alias for ``get_object``."""
        return await self.get_object(key)

    async def delete_object(self, key: str) -> bool:
        """Delete ``key`` if it exists inside ``self.root``."""
        return await asyncio.to_thread(self._delete_sync, key)

    async def delete(self, key: str) -> bool:
        """Alias for ``delete_object``."""
        return await self.delete_object(key)

    async def exists(self, key: str) -> bool:
        """Return True if ``key`` exists inside ``self.root``."""
        return await asyncio.to_thread(self._exists_sync, key)


__all__ = [
    "DEFAULT_ALLOWED_MIME_TYPES",
    "DEFAULT_MAX_UPLOAD_BYTES",
    "LocalMediaStorage",
    "MediaFile",
    "MediaValidationError",
    "detect_mime_type",
    "sanitize_filename",
    "validate_media_upload",
]
