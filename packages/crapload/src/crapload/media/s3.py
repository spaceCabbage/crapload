"""Pure-Python AWS Signature Version 4 S3-compatible object storage client (S3/R2/B2/MinIO)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import urllib.error
import urllib.request
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlparse

from crapload.media.storage import MediaValidationError, sanitize_filename
from crapload.orm.fields import utc_now
from crapload.utils.crypto import sha256_hex
from crapload.utils.ulid import generate_ulid


def _hmac_sha256(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def _derive_sigv4_signing_key(
    secret_key: str, date_stamp: str, region: str, service: str = "s3"
) -> bytes:
    k_date = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    return _hmac_sha256(k_service, "aws4_request")


def _rfc3986_quote(value: str, *, safe: str = "-_.~") -> str:
    return quote(value, safe=safe)


def _normalize_key(key: str) -> str:
    cleaned = key.lstrip("/")
    if not cleaned or "\x00" in cleaned:
        raise MediaValidationError("Invalid S3 object key")
    parts = [p for p in cleaned.split("/") if p]
    if not parts or any(p in {".", ".."} for p in parts):
        raise MediaValidationError(f"Unsafe S3 object key: {key!r}")
    return "/".join(parts)


class S3Storage:
    """Pure-stdlib S3-compatible storage backend implementing AWS Signature Version 4."""

    backend_name = "s3"

    def __init__(
        self,
        endpoint: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        region: str = "us-east-1",
        *,
        timeout: float = 30.0,
    ) -> None:
        if not endpoint:
            raise ValueError("S3Storage requires a non-empty endpoint URL")
        if not bucket:
            raise ValueError("S3Storage requires a non-empty bucket name")
        if not access_key or not secret_key:
            raise ValueError("S3Storage requires access_key and secret_key")

        parsed = urlparse(endpoint.rstrip("/"))
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"Invalid S3 endpoint URL: {endpoint!r}")

        self.endpoint = endpoint.rstrip("/")
        self._scheme = parsed.scheme
        self._host = parsed.netloc
        self._base_path = parsed.path.rstrip("/")
        self.bucket = bucket.strip("/")
        self.access_key = access_key
        self.secret_key = secret_key
        self.region = region or "us-east-1"
        self.timeout = float(timeout)

    def generate_key(self, filename: str = "file", *, prefix: str = "") -> str:
        """Generate a safe ULID-prefixed object key."""
        safe_name = sanitize_filename(filename)
        uid = generate_ulid()
        clean_prefix = "/".join(
            part for part in prefix.strip("/").split("/") if part and part not in {".", ".."}
        )
        leaf = f"{uid}-{safe_name}"
        return f"{clean_prefix}/{leaf}" if clean_prefix else leaf

    def _canonical_uri(self, key: str) -> str:
        normalized = _normalize_key(key)
        quoted_bucket = _rfc3986_quote(self.bucket)
        quoted_key = _rfc3986_quote(normalized, safe="-_.~/")
        if self._base_path:
            quoted_base = _rfc3986_quote(self._base_path, safe="-_.~/")
            return f"{quoted_base}/{quoted_bucket}/{quoted_key}"
        return f"/{quoted_bucket}/{quoted_key}"

    def _build_signed_headers(
        self,
        *,
        method: str,
        key: str,
        payload_hash: str,
        extra_headers: Mapping[str, str] | None = None,
        now: datetime | None = None,
    ) -> tuple[str, dict[str, str]]:
        dt = (now or utc_now()).astimezone(UTC)
        amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = dt.strftime("%Y%m%d")
        canonical_uri = self._canonical_uri(key)

        headers_lower: dict[str, str] = {
            "host": self._host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if extra_headers:
            for k, v in extra_headers.items():
                headers_lower[str(k).strip().lower()] = " ".join(str(v).strip().split())

        sorted_names = sorted(headers_lower)
        canonical_headers = "".join(f"{name}:{headers_lower[name]}\n" for name in sorted_names)
        signed_headers = ";".join(sorted_names)

        canonical_request = "\n".join(
            [
                method.upper(),
                canonical_uri,
                "",  # empty query string
                canonical_headers,
                signed_headers,
                payload_hash,
            ]
        )
        scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                sha256_hex(canonical_request),
            ]
        )
        signing_key = _derive_sigv4_signing_key(self.secret_key, date_stamp, self.region, "s3")
        signature = hmac.new(
            signing_key, string_to_sign.encode("utf-8"), hashlib.sha256
        ).hexdigest()

        auth_header = (
            f"AWS4-HMAC-SHA256 Credential={self.access_key}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )
        out_headers = dict(headers_lower)
        out_headers["authorization"] = auth_header
        url = f"{self._scheme}://{self._host}{canonical_uri}"
        return url, out_headers

    def presign_url(
        self,
        method: str,
        key: str,
        expires: int = 3600,
        *,
        headers: Mapping[str, str] | None = None,
        now: datetime | None = None,
    ) -> str:
        """Generate an AWS SigV4 presigned URL for ``GET`` or ``PUT`` (or ``HEAD``/``DELETE``)."""
        upper_method = method.upper()
        if upper_method not in {"GET", "PUT", "HEAD", "DELETE"}:
            raise ValueError(f"Unsupported presigned HTTP method: {method!r}")
        if expires < 1 or expires > 604800:
            raise ValueError("expires must be between 1 and 604800 seconds")

        dt = (now or utc_now()).astimezone(UTC)
        amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = dt.strftime("%Y%m%d")
        scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        canonical_uri = self._canonical_uri(key)

        headers_lower: dict[str, str] = {"host": self._host}
        if headers:
            for k, v in headers.items():
                headers_lower[str(k).strip().lower()] = " ".join(str(v).strip().split())
        sorted_names = sorted(headers_lower)
        canonical_headers = "".join(f"{name}:{headers_lower[name]}\n" for name in sorted_names)
        signed_headers = ";".join(sorted_names)

        query_params: dict[str, str] = {
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
            "X-Amz-Credential": f"{self.access_key}/{scope}",
            "X-Amz-Date": amz_date,
            "X-Amz-Expires": str(int(expires)),
            "X-Amz-SignedHeaders": signed_headers,
        }
        canonical_qs = "&".join(
            f"{_rfc3986_quote(k)}={_rfc3986_quote(query_params[k])}" for k in sorted(query_params)
        )
        canonical_request = "\n".join(
            [
                upper_method,
                canonical_uri,
                canonical_qs,
                canonical_headers,
                signed_headers,
                "UNSIGNED-PAYLOAD",
            ]
        )
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                sha256_hex(canonical_request),
            ]
        )
        signing_key = _derive_sigv4_signing_key(self.secret_key, date_stamp, self.region, "s3")
        signature = hmac.new(
            signing_key, string_to_sign.encode("utf-8"), hashlib.sha256
        ).hexdigest()

        return f"{self._scheme}://{self._host}{canonical_uri}?{canonical_qs}&X-Amz-Signature={signature}"

    def _request_sync(
        self,
        *,
        method: str,
        key: str,
        data: bytes | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        body = data if data is not None else b""
        payload_hash = sha256_hex(body)
        url, signed_headers = self._build_signed_headers(
            method=method,
            key=key,
            payload_hash=payload_hash,
            extra_headers=extra_headers,
        )
        req = urllib.request.Request(
            url,
            data=data,
            headers=signed_headers,
            method=method.upper(),
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status = getattr(resp, "status", 200)
                resp_headers = {str(k).lower(): str(v) for k, v in resp.headers.items()}
                raw = resp.read()
                return int(status), resp_headers, raw
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            if exc.code == 404 and method.upper() in {"GET", "DELETE"}:
                raise FileNotFoundError(f"S3 object not found: {key!r}") from exc
            raise RuntimeError(
                f"S3 {method} {key!r} failed with HTTP {exc.code}: {err_body}"
            ) from exc

    async def put_object(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> dict[str, Any]:
        """Upload ``data`` to S3/R2/B2/MinIO at ``key`` using SigV4."""
        raw = bytes(data)
        status, resp_headers, _ = await asyncio.to_thread(
            self._request_sync,
            method="PUT",
            key=key,
            data=raw,
            extra_headers={
                "Content-Type": content_type,
                "Content-Length": str(len(raw)),
            },
        )
        return {
            "key": _normalize_key(key),
            "status": status,
            "etag": resp_headers.get("etag", "").strip('"'),
            "size_bytes": len(raw),
        }

    async def get_object(self, key: str) -> bytes:
        """Download object bytes from ``key`` using SigV4."""
        _, _, raw = await asyncio.to_thread(self._request_sync, method="GET", key=key)
        return raw

    async def delete_object(self, key: str) -> bool:
        """Delete object ``key`` using SigV4."""
        try:
            status, _, _ = await asyncio.to_thread(self._request_sync, method="DELETE", key=key)
        except FileNotFoundError:
            return False
        return status in {200, 202, 204}


__all__ = ["S3Storage"]
