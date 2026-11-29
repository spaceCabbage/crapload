"""Monotonic Crockford Base32 ULID generator and validator."""

from __future__ import annotations

import secrets
import threading
import time

_ENCODING = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_DECODE: dict[str, int] = {ch: idx for idx, ch in enumerate(_ENCODING)}

_MAX_TIMESTAMP_MS = (1 << 48) - 1
_MAX_RANDOM_80 = (1 << 80) - 1

_lock = threading.Lock()
_last_timestamp_ms = -1
_last_random = 0


def _encode_ulid(timestamp_ms: int, random_bits: int) -> str:
    value = (timestamp_ms << 80) | random_bits
    chars = [""] * 26
    for idx in range(25, -1, -1):
        chars[idx] = _ENCODING[value & 0x1F]
        value >>= 5
    return "".join(chars)


def generate_ulid(timestamp_ms: int | None = None) -> str:
    """Generate a monotonic 26-character Crockford Base32 ULID.

    Args:
        timestamp_ms: Optional 48-bit Unix epoch timestamp in milliseconds.
            Defaults to the current wall clock time.

    Raises:
        ValueError: If ``timestamp_ms`` is outside the 48-bit unsigned range.
        OverflowError: If more than ``2**80`` ULIDs are generated in the same millisecond.
    """
    global _last_timestamp_ms, _last_random

    if timestamp_ms is not None and (timestamp_ms < 0 or timestamp_ms > _MAX_TIMESTAMP_MS):
        raise ValueError(f"timestamp_ms must be between 0 and {_MAX_TIMESTAMP_MS}")

    with _lock:
        if timestamp_ms is None:
            now_ms = time.time_ns() // 1_000_000
            if now_ms <= _last_timestamp_ms:
                next_random = _last_random + 1
                if next_random > _MAX_RANDOM_80:
                    raise OverflowError("ULID random payload overflow within the same millisecond")
                _last_random = next_random
                ts = _last_timestamp_ms
                rand = _last_random
            else:
                ts = now_ms
                rand = secrets.randbits(80)
                _last_timestamp_ms = ts
                _last_random = rand
        elif timestamp_ms == _last_timestamp_ms:
            next_random = _last_random + 1
            if next_random > _MAX_RANDOM_80:
                raise OverflowError("ULID random payload overflow within the same millisecond")
            _last_random = next_random
            ts = timestamp_ms
            rand = _last_random
        elif timestamp_ms > _last_timestamp_ms:
            ts = timestamp_ms
            rand = secrets.randbits(80)
            _last_timestamp_ms = ts
            _last_random = rand
        else:
            ts = timestamp_ms
            rand = secrets.randbits(80)

    return _encode_ulid(ts, rand)


def is_valid_ulid(value: str) -> bool:
    """Return True if ``value`` is a valid 26-character Crockford Base32 ULID."""
    if not isinstance(value, str) or len(value) != 26:
        return False
    upper = value.upper()
    if upper[0] > "7":
        return False
    return all(ch in _DECODE for ch in upper)


def ulid_timestamp_ms(value: str) -> int:
    """Validate a ULID string and decode its 48-bit millisecond timestamp."""
    if not is_valid_ulid(value):
        raise ValueError(f"Invalid ULID: {value!r}")
    upper = value.upper()
    ts = 0
    for ch in upper[:10]:
        ts = (ts << 5) | _DECODE[ch]
    return ts
