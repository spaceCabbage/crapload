"""Authenticated media upload CBV with MIME sniffing, size checks, and storage persistence."""

from __future__ import annotations

import base64
import binascii
from email.parser import BytesParser
from email.policy import default as email_default_policy
from typing import TYPE_CHECKING, Any

from crapload.auth.sessions import _resolve_default_db_or_none
from crapload.cbv import APIView, IsAuthenticated
from crapload.config import Settings
from crapload.http.exceptions import BadRequestError, ValidationFailedError
from crapload.http.response import JSONResponse, Response
from crapload.media.s3 import S3Storage
from crapload.media.storage import (
    DEFAULT_MAX_UPLOAD_BYTES,
    LocalMediaStorage,
    MediaFile,
    MediaValidationError,
    sanitize_filename,
    validate_media_upload,
)
from crapload.utils.crypto import sha256_hex

if TYPE_CHECKING:
    from crapload.http.request import Request


def _extract_multipart_file(content_type: str, body: bytes) -> tuple[str, bytes]:
    raw_mime = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1") + body
    msg = BytesParser(policy=email_default_policy).parsebytes(raw_mime)
    if not msg.is_multipart():
        raise BadRequestError("Malformed multipart/form-data upload")
    for part in msg.iter_parts():
        filename = part.get_filename()
        disposition = part.get_content_disposition()
        name = part.get_param("name", header="content-disposition")
        if filename or name == "file" or disposition == "form-data":
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes) and (filename or name == "file"):
                return filename or "upload.bin", payload
    raise BadRequestError("No file part found in multipart upload")


def _resolve_storage(settings: Settings) -> LocalMediaStorage | S3Storage:
    mode = getattr(settings, "media_backend", "auto").strip().lower()
    if mode != "local" and (
        settings.s3_endpoint
        and settings.s3_bucket
        and settings.s3_access_key
        and settings.s3_secret_key
    ):
        return S3Storage(
            endpoint=settings.s3_endpoint,
            bucket=settings.s3_bucket,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key,
            region=getattr(settings, "s3_region", "us-east-1"),
        )
    return LocalMediaStorage(settings.media_root)


class MediaUploadView(APIView):
    """Authenticated endpoint validating MIME magic bytes and size before saving media."""

    permission_classes = (IsAuthenticated,)
    max_bytes: int = DEFAULT_MAX_UPLOAD_BYTES
    allowed_types: tuple[str, ...] | None = None
    storage: LocalMediaStorage | S3Storage | None = None

    async def _parse_upload(self, request: Request) -> tuple[str, bytes]:
        content_type = request.headers.get("content-type", "").lower()
        if content_type.startswith("multipart/form-data"):
            body = await request.body()
            return _extract_multipart_file(request.headers.get("content-type", ""), body)

        if content_type.startswith("application/json"):
            data = await request.json()
            if not isinstance(data, dict):
                raise BadRequestError("JSON upload body must be an object")
            filename = str(data.get("filename") or "upload.bin")
            encoded = data.get("content_base64") or data.get("data_base64")
            if not isinstance(encoded, str) or not encoded:
                raise BadRequestError("Missing 'content_base64' in JSON upload")
            try:
                raw = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise BadRequestError("Invalid base64 media payload") from exc
            return filename, raw

        raw = await request.body()
        filename = (
            request.headers.get("x-filename")
            or request.query_params.get("filename")
            or "upload.bin"
        )
        return filename, raw

    async def post(self, request: Request, **kwargs: Any) -> Response:
        app = request.app
        settings = app.settings if app is not None else Settings()
        db = _resolve_default_db_or_none(app.db if app is not None else None)

        raw_filename, data = await self._parse_upload(request)
        filename = sanitize_filename(raw_filename)

        try:
            detected_mime = validate_media_upload(
                data,
                filename,
                max_bytes=self.max_bytes,
                allowed_types=self.allowed_types,
            )
        except MediaValidationError as exc:
            raise ValidationFailedError(
                str(exc),
                details={"fields": {"file": [str(exc)]}},
            ) from exc

        backend = self.storage or _resolve_storage(settings)
        key = backend.generate_key(filename)
        await backend.put_object(key, data, content_type=detected_mime)

        digest = sha256_hex(data)
        owner_pk = getattr(request.user, "pk", None)
        owner_id = str(owner_pk) if owner_pk is not None else None
        backend_name = getattr(backend, "backend_name", "local")

        record_id: str | None = None
        if db is not None:
            record = await MediaFile.objects.create(
                db=db,
                key=key,
                filename=filename,
                content_type=detected_mime,
                size_bytes=len(data),
                sha256=digest,
                owner_id=owner_id,
                backend=backend_name,
            )
            record_id = str(record.pk)

        return JSONResponse(
            {
                "id": record_id,
                "key": key,
                "filename": filename,
                "content_type": detected_mime,
                "size_bytes": len(data),
                "sha256": digest,
                "owner_id": owner_id,
                "backend": backend_name,
            },
            status_code=201,
        )


__all__ = ["MediaUploadView"]
