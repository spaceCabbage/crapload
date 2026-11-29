"""Pure-stdlib provider-agnostic async AI/LLM client with SSE streaming & LiveView push."""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from typing import Any

_DEFAULT_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "ollama": "http://127.0.0.1:11434/v1",
}

_DEFAULT_MODELS: dict[str, str] = {
    "openai": "gpt-4o-mini",
    "anthropic": "claude-sonnet-4-20250514",
    "gemini": "gemini-2.0-flash",
    "ollama": "llama3.2",
}

_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)

type CompleteTransport = Callable[
    [str, dict[str, str], bytes, float],
    tuple[int, str] | Any,
]
type StreamTransport = Callable[
    [str, dict[str, str], bytes, float],
    AsyncIterator[str | bytes] | Any,
]


@dataclass(slots=True)
class AIChunk:
    """Single incremental token/delta chunk from a streaming LLM completion."""

    delta: str = ""
    finish_reason: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    model: str = ""
    raw: dict[str, Any] | None = None


@dataclass(slots=True)
class AIResponse:
    """Completed LLM response with normalized token counts and optional parsed JSON."""

    content: str
    model: str = ""
    provider: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    finish_reason: str | None = None
    parsed_json: Any = None
    raw: dict[str, Any] | None = None


class AIError(Exception):
    """Raised when an AI provider request or structured output parsing fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        provider: str = "",
        details: Any = None,
    ) -> None:
        self.status_code = status_code
        self.provider = provider
        self.details = details
        super().__init__(message)


def _extract_json(text: str, *, provider: str = "") -> Any:
    """Extract and parse JSON from a raw model response (stripping markdown code fences)."""
    cleaned = text.strip()
    fence_match = _JSON_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        for opener, closer in (("{", "}"), ("[", "]")):
            start = cleaned.find(opener)
            end = cleaned.rfind(closer)
            if start != -1 and end > start:
                try:
                    return json.loads(cleaned[start : end + 1])
                except json.JSONDecodeError:
                    continue
        raise AIError("Model response is not valid JSON", provider=provider, details=text) from None


def _urllib_post_json(
    url: str,
    headers: dict[str, str],
    body: bytes,
    timeout: float,
) -> tuple[int, str]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return int(resp.status), resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace") if exc.fp is not None else ""
        return int(exc.code), raw


async def _iter_http_sse_lines(
    url: str,
    headers: dict[str, str],
    body: bytes,
    timeout: float,
    *,
    provider: str = "",
) -> AsyncIterator[str]:
    """Pure-stdlib async HTTP/1.1 SSE line reader built on ``asyncio.open_connection``."""
    parsed = urllib.parse.urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise AIError(f"Unsupported URL scheme {parsed.scheme!r}", provider=provider)
    host = parsed.hostname
    if not host:
        raise AIError(f"Missing host in URL {url!r}", provider=provider)
    port = parsed.port or (443 if scheme == "https" else 80)
    target_path = parsed.path or "/"
    if parsed.query:
        target_path = f"{target_path}?{parsed.query}"

    ssl_ctx = ssl.create_default_context() if scheme == "https" else None
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(host, port, ssl=ssl_ctx),
        timeout=timeout,
    )
    try:
        host_header = f"{host}:{port}" if parsed.port else host
        req_headers = {
            "Host": host_header,
            "Accept": "text/event-stream",
            "Connection": "close",
            "Content-Length": str(len(body)),
            **headers,
        }
        head_lines = [f"POST {target_path} HTTP/1.1"]
        for k, v in req_headers.items():
            head_lines.append(f"{k}: {v}")
        raw_req = ("\r\n".join(head_lines) + "\r\n\r\n").encode("ascii") + body
        writer.write(raw_req)
        await writer.drain()

        status_line = await asyncio.wait_for(reader.readline(), timeout=timeout)
        if not status_line:
            raise AIError("Empty HTTP response from AI provider", provider=provider)
        parts = status_line.decode("latin-1").strip().split(" ", 2)
        if len(parts) < 2:
            raise AIError(f"Malformed HTTP status line: {status_line!r}", provider=provider)
        status_code = int(parts[1])

        resp_headers: dict[str, str] = {}
        while True:
            hdr_line = await asyncio.wait_for(reader.readline(), timeout=timeout)
            if not hdr_line or hdr_line in (b"\r\n", b"\n"):
                break
            decoded = hdr_line.decode("latin-1").strip()
            if ":" in decoded:
                hname, hval = decoded.split(":", 1)
                resp_headers[hname.strip().lower()] = hval.strip()

        is_chunked = "chunked" in resp_headers.get("transfer-encoding", "").lower()

        if status_code >= 400:
            err_body = await _read_error_body(reader, is_chunked=is_chunked, timeout=timeout)
            raise AIError(
                err_body or f"AI provider HTTP {status_code}",
                status_code=status_code,
                provider=provider,
                details=err_body,
            )

        if is_chunked:
            buffer = b""
            while True:
                size_line = await asyncio.wait_for(reader.readline(), timeout=timeout)
                if not size_line:
                    break
                size_hex = size_line.decode("latin-1").strip().split(";", 1)[0]
                if not size_hex:
                    continue
                chunk_size = int(size_hex, 16)
                if chunk_size == 0:
                    break
                chunk_data = await asyncio.wait_for(reader.readexactly(chunk_size), timeout=timeout)
                await asyncio.wait_for(reader.readline(), timeout=timeout)
                buffer += chunk_data
                while b"\n" in buffer:
                    line_bytes, buffer = buffer.split(b"\n", 1)
                    yield line_bytes.decode("utf-8", errors="replace").rstrip("\r")
            if buffer:
                yield buffer.decode("utf-8", errors="replace").rstrip("\r")
        else:
            while True:
                raw_line = await asyncio.wait_for(reader.readline(), timeout=timeout)
                if not raw_line:
                    break
                yield raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
    finally:
        writer.close()


async def _read_error_body(
    reader: asyncio.StreamReader,
    *,
    is_chunked: bool,
    timeout: float,
) -> str:
    if not is_chunked:
        raw = await asyncio.wait_for(reader.read(65536), timeout=timeout)
        return raw.decode("utf-8", errors="replace")

    chunks: list[bytes] = []
    while True:
        size_line = await asyncio.wait_for(reader.readline(), timeout=timeout)
        if not size_line:
            break
        size_hex = size_line.decode("latin-1").strip().split(";", 1)[0]
        if not size_hex:
            continue
        chunk_size = int(size_hex, 16)
        if chunk_size == 0:
            break
        chunks.append(await asyncio.wait_for(reader.readexactly(chunk_size), timeout=timeout))
        await asyncio.wait_for(reader.readline(), timeout=timeout)
    return b"".join(chunks).decode("utf-8", errors="replace")


async def stream_to_live_socket(
    stream_iter: AsyncIterator[AIChunk],
    live_socket: Any,
    target: str,
) -> AIResponse:
    """Consume an async ``AIChunk`` stream and push deltas live via ``live_socket.stream_chunk``."""
    parts: list[str] = []
    model = ""
    finish_reason: str | None = None
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0

    accepts_done = False
    stream_fn = getattr(live_socket, "stream_chunk", None)
    if callable(stream_fn):
        try:
            sig = inspect.signature(stream_fn)
            accepts_done = "done" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
        except (TypeError, ValueError):
            accepts_done = False

    async for chunk in stream_iter:
        if chunk.model:
            model = chunk.model
        if chunk.finish_reason is not None:
            finish_reason = chunk.finish_reason
        if chunk.prompt_tokens:
            prompt_tokens = chunk.prompt_tokens
        if chunk.completion_tokens:
            completion_tokens = chunk.completion_tokens
        if chunk.total_tokens:
            total_tokens = chunk.total_tokens

        if chunk.delta:
            parts.append(chunk.delta)
            if callable(stream_fn):
                res = stream_fn(target, chunk.delta)
                if inspect.isawaitable(res):
                    await res

    if callable(stream_fn) and accepts_done:
        res = stream_fn(target, "", done=True)
        if inspect.isawaitable(res):
            await res

    return AIResponse(
        content="".join(parts),
        model=model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens or (prompt_tokens + completion_tokens),
        finish_reason=finish_reason,
    )


class AIClient:
    """Provider-agnostic async LLM client (OpenAI, Anthropic, Gemini, Ollama)."""

    stream_to_live_socket = staticmethod(stream_to_live_socket)

    def __init__(
        self,
        *,
        provider: str = "openai",
        api_key: str = "",
        model: str | None = None,
        base_url: str | None = None,
        timeout: float = 60.0,
        headers: dict[str, str] | None = None,
        transport: CompleteTransport | None = None,
        stream_transport: StreamTransport | None = None,
    ) -> None:
        self.provider = provider.strip().lower()
        self.api_key = api_key
        self.model = model or _DEFAULT_MODELS.get(self.provider, "gpt-4o-mini")
        default_base = _DEFAULT_BASE_URLS.get(self.provider, _DEFAULT_BASE_URLS["openai"])
        self.base_url = (base_url or default_base).rstrip("/")
        self.timeout = float(timeout)
        self.headers = dict(headers or {})
        self._transport = transport
        self._stream_transport = stream_transport

    def _is_openai_compatible(self) -> bool:
        return self.provider not in {"anthropic", "gemini"}

    def _build_request(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        model: str | None,
        system: str | None,
        temperature: float,
        max_tokens: int,
        stream: bool,
        json_schema: dict[str, Any] | None = None,
        response_format: str | None = None,
    ) -> tuple[str, dict[str, str], bytes]:
        resolved_model = model or self.model
        wants_json = json_schema is not None or response_format == "json"

        if self.provider == "anthropic":
            url = f"{self.base_url}/messages"
            headers = {
                "Content-Type": "application/json",
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                **self.headers,
            }
            system_parts = [system] if system else []
            conv_msgs: list[dict[str, Any]] = []
            for msg in messages:
                role = str(msg.get("role", "user"))
                content = msg.get("content", "")
                if role == "system":
                    system_parts.append(str(content))
                else:
                    conv_msgs.append({"role": role, "content": content})
            if wants_json:
                hint = (
                    f"Respond strictly with valid JSON matching schema: {json.dumps(json_schema)}"
                    if json_schema is not None
                    else "Respond strictly with valid JSON only."
                )
                system_parts.append(hint)

            payload: dict[str, Any] = {
                "model": resolved_model,
                "messages": conv_msgs,
                "max_tokens": int(max_tokens),
                "temperature": float(temperature),
                "stream": stream,
            }
            if system_parts:
                payload["system"] = "\n\n".join(system_parts)
            return url, headers, json.dumps(payload).encode("utf-8")

        if self.provider == "gemini":
            action = "streamGenerateContent?alt=sse" if stream else "generateContent"
            sep = "&" if "?" in action else "?"
            key_param = f"{sep}key={urllib.parse.quote(self.api_key)}" if self.api_key else ""
            url = f"{self.base_url}/models/{resolved_model}:{action}{key_param}"
            headers = {"Content-Type": "application/json", **self.headers}

            system_parts = [system] if system else []
            contents: list[dict[str, Any]] = []
            for msg in messages:
                role = str(msg.get("role", "user"))
                text = str(msg.get("content", ""))
                if role == "system":
                    system_parts.append(text)
                else:
                    gemini_role = "model" if role == "assistant" else "user"
                    contents.append({"role": gemini_role, "parts": [{"text": text}]})

            gen_cfg: dict[str, Any] = {
                "temperature": float(temperature),
                "maxOutputTokens": int(max_tokens),
            }
            if wants_json:
                gen_cfg["responseMimeType"] = "application/json"
                if json_schema is not None:
                    gen_cfg["responseSchema"] = json_schema

            payload = {
                "contents": contents,
                "generationConfig": gen_cfg,
            }
            if system_parts:
                payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
            return url, headers, json.dumps(payload).encode("utf-8")

        # OpenAI, Ollama, and custom OpenAI-compatible endpoints
        url = f"{self.base_url}/chat/completions"
        headers = {"Content-Type": "application/json", **self.headers}
        if self.api_key:
            headers.setdefault("Authorization", f"Bearer {self.api_key}")

        oai_messages: list[dict[str, Any]] = []
        if system:
            oai_messages.append({"role": "system", "content": system})
        for msg in messages:
            oai_messages.append(dict(msg))

        payload = {
            "model": resolved_model,
            "messages": oai_messages,
            "temperature": float(temperature),
            "max_tokens": int(max_tokens),
            "stream": stream,
        }
        if json_schema is not None and self.provider != "ollama":
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "response",
                    "schema": json_schema,
                    "strict": True,
                },
            }
        elif wants_json:
            payload["response_format"] = {"type": "json_object"}
        return url, headers, json.dumps(payload).encode("utf-8")

    def _parse_complete_response(
        self,
        raw: dict[str, Any],
        *,
        requested_model: str,
        wants_json: bool,
    ) -> AIResponse:
        if self.provider == "anthropic":
            blocks = raw.get("content") or []
            text = "".join(
                str(b.get("text", ""))
                for b in blocks
                if isinstance(b, dict) and b.get("type") == "text"
            )
            usage = raw.get("usage") or {}
            pt = int(usage.get("input_tokens") or 0)
            ct = int(usage.get("output_tokens") or 0)
            resp = AIResponse(
                content=text,
                model=str(raw.get("model") or requested_model),
                provider=self.provider,
                prompt_tokens=pt,
                completion_tokens=ct,
                total_tokens=pt + ct,
                finish_reason=raw.get("stop_reason"),
                raw=raw,
            )
        elif self.provider == "gemini":
            candidates = raw.get("candidates") or []
            first = candidates[0] if candidates else {}
            parts = ((first.get("content") or {}).get("parts")) or []
            text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))
            usage = raw.get("usageMetadata") or {}
            pt = int(usage.get("promptTokenCount") or 0)
            ct = int(usage.get("candidatesTokenCount") or 0)
            tt = int(usage.get("totalTokenCount") or (pt + ct))
            resp = AIResponse(
                content=text,
                model=str(raw.get("modelVersion") or requested_model),
                provider=self.provider,
                prompt_tokens=pt,
                completion_tokens=ct,
                total_tokens=tt,
                finish_reason=first.get("finishReason"),
                raw=raw,
            )
        else:
            choices = raw.get("choices") or []
            first = choices[0] if choices else {}
            message = first.get("message") or {}
            text = str(message.get("content") or "")
            usage = raw.get("usage") or {}
            pt = int(usage.get("prompt_tokens") or 0)
            ct = int(usage.get("completion_tokens") or 0)
            tt = int(usage.get("total_tokens") or (pt + ct))
            resp = AIResponse(
                content=text,
                model=str(raw.get("model") or requested_model),
                provider=self.provider,
                prompt_tokens=pt,
                completion_tokens=ct,
                total_tokens=tt,
                finish_reason=first.get("finish_reason"),
                raw=raw,
            )

        if wants_json:
            resp.parsed_json = _extract_json(resp.content, provider=self.provider)
        return resp

    def _parse_sse_payload(self, data_str: str) -> AIChunk | None:
        if not data_str or data_str == "[DONE]":
            return None
        try:
            obj = json.loads(data_str)
        except json.JSONDecodeError:
            return None
        if not isinstance(obj, dict):
            return None

        if self.provider == "anthropic":
            ev_type = obj.get("type")
            if ev_type == "message_start":
                msg = obj.get("message") or {}
                usage = msg.get("usage") or {}
                return AIChunk(
                    delta="",
                    prompt_tokens=int(usage.get("input_tokens") or 0),
                    model=str(msg.get("model") or ""),
                    raw=obj,
                )
            if ev_type == "content_block_delta":
                delta_obj = obj.get("delta") or {}
                if delta_obj.get("type") == "text_delta":
                    return AIChunk(delta=str(delta_obj.get("text") or ""), raw=obj)
                return None
            if ev_type == "message_delta":
                delta_obj = obj.get("delta") or {}
                usage = obj.get("usage") or {}
                return AIChunk(
                    delta="",
                    finish_reason=delta_obj.get("stop_reason"),
                    completion_tokens=int(usage.get("output_tokens") or 0),
                    raw=obj,
                )
            return None

        if self.provider == "gemini":
            candidates = obj.get("candidates") or []
            first = candidates[0] if candidates else {}
            parts = ((first.get("content") or {}).get("parts")) or []
            delta = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))
            usage = obj.get("usageMetadata") or {}
            return AIChunk(
                delta=delta,
                finish_reason=first.get("finishReason"),
                prompt_tokens=int(usage.get("promptTokenCount") or 0),
                completion_tokens=int(usage.get("candidatesTokenCount") or 0),
                total_tokens=int(usage.get("totalTokenCount") or 0),
                model=str(obj.get("modelVersion") or ""),
                raw=obj,
            )

        # OpenAI / Ollama SSE format
        choices = obj.get("choices") or []
        first = choices[0] if choices else {}
        delta_obj = first.get("delta") or {}
        usage = obj.get("usage") or {}
        return AIChunk(
            delta=str(delta_obj.get("content") or ""),
            finish_reason=first.get("finish_reason"),
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            total_tokens=int(usage.get("total_tokens") or 0),
            model=str(obj.get("model") or ""),
            raw=obj,
        )

    async def complete(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        model: str | None = None,
        system: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 4096,
        json_schema: dict[str, Any] | None = None,
        response_format: str | None = None,
    ) -> AIResponse:
        """Execute a non-streaming completion request and return normalized ``AIResponse``."""
        resolved_model = model or self.model
        wants_json = json_schema is not None or response_format == "json"
        url, headers, body = self._build_request(
            messages,
            model=resolved_model,
            system=system,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=False,
            json_schema=json_schema,
            response_format=response_format,
        )

        if self._transport is not None:
            res = self._transport(url, headers, body, self.timeout)
            if inspect.isawaitable(res):
                res = await res
            status_code, raw_body = res
        else:
            status_code, raw_body = await asyncio.to_thread(
                _urllib_post_json,
                url,
                headers,
                body,
                self.timeout,
            )

        if status_code >= 400:
            raise AIError(
                raw_body or f"AI provider HTTP {status_code}",
                status_code=status_code,
                provider=self.provider,
                details=raw_body,
            )

        try:
            parsed = json.loads(raw_body)
        except json.JSONDecodeError as exc:
            raise AIError(
                "Invalid JSON response from AI provider",
                status_code=status_code,
                provider=self.provider,
                details=raw_body,
            ) from exc

        return self._parse_complete_response(
            parsed,
            requested_model=resolved_model,
            wants_json=wants_json,
        )

    async def stream(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        model: str | None = None,
        system: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 4096,
    ) -> AsyncIterator[AIChunk]:
        """Yield ``AIChunk`` objects incrementally from a provider SSE stream."""
        resolved_model = model or self.model
        url, headers, body = self._build_request(
            messages,
            model=resolved_model,
            system=system,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
        )

        if self._stream_transport is not None:
            line_iter = self._stream_transport(url, headers, body, self.timeout)
            if inspect.isawaitable(line_iter):
                line_iter = await line_iter
        else:
            line_iter = _iter_http_sse_lines(
                url,
                headers,
                body,
                self.timeout,
                provider=self.provider,
            )

        data_lines: list[str] = []
        async for raw_line in line_iter:
            line = (
                raw_line.decode("utf-8", errors="replace")
                if isinstance(raw_line, (bytes, bytearray))
                else str(raw_line)
            ).rstrip("\r\n")

            if line == "":
                if data_lines:
                    joined = "\n".join(data_lines).strip()
                    data_lines.clear()
                    if joined == "[DONE]":
                        return
                    chunk = self._parse_sse_payload(joined)
                    if chunk is not None:
                        yield chunk
                continue

            if line.startswith(":"):
                continue
            if line.startswith("data:"):
                payload = line[5:].lstrip()
                if payload == "[DONE]":
                    data_lines.clear()
                    return
                data_lines.append(payload)

        if data_lines:
            joined = "\n".join(data_lines).strip()
            if joined and joined != "[DONE]":
                chunk = self._parse_sse_payload(joined)
                if chunk is not None:
                    yield chunk


__all__ = [
    "AIChunk",
    "AIClient",
    "AIError",
    "AIResponse",
    "stream_to_live_socket",
]
