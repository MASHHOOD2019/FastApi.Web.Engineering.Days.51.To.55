"""Signed webhook receiver core for an AI evaluation service.

Pure standard library. The HTTP layer (see app.py) hands this module the
exact raw request bytes plus the timestamp and signature headers; this
module decides, deterministically, whether the delivery is accepted.

Security properties, in the order they are enforced:
  1. Payload size cap, checked before any parsing or hashing of note.
  2. Timestamp freshness window (replay protection). The timestamp is part
     of the signed content, so it cannot be refreshed by an attacker.
  3. HMAC-SHA256 over "timestamp.raw_body" verified against every active
     secret (current plus a previous secret during rotation overlap) using
     constant-time comparison. Verification happens on the raw bytes,
     never on re-serialised JSON.
  4. JSON parsing and field validation only after authenticity is proven.
  5. Event ID deduplication with a TTL and a bounded store, so legitimate
     sender retries are acknowledged without re-running business logic.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional, Sequence

DEFAULT_TOLERANCE_SECONDS = 300          # 5 minutes, the common default
DEFAULT_MAX_PAYLOAD_BYTES = 64 * 1024    # job events are small; cap abuse
DEFAULT_DEDUP_TTL_SECONDS = 3600.0       # remember IDs well past the window
DEFAULT_DEDUP_MAX_ENTRIES = 10_000       # hard bound on memory

ALLOWED_EVENT_TYPES = frozenset(
    {"job.completed", "job.failed", "evaluation.completed", "evaluation.failed"}
)
ALLOWED_STATUSES = frozenset({"completed", "failed", "succeeded"})


class Decision(Enum):
    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    BAD_SIGNATURE = "bad_signature"
    STALE_TIMESTAMP = "stale_timestamp"
    OVERSIZED = "oversized"
    MALFORMED = "malformed"


@dataclass(frozen=True)
class Secret:
    """One signing secret. ``expires_at`` (epoch seconds) bounds how long a
    previous secret stays acceptable during rotation; None means no expiry
    (use for the current secret only)."""

    value: bytes
    expires_at: Optional[float] = None

    def __post_init__(self) -> None:
        if not isinstance(self.value, (bytes, bytearray)) or len(self.value) < 16:
            raise ValueError("secret must be at least 16 bytes")
        object.__setattr__(self, "value", bytes(self.value))
        if self.expires_at is not None and self.expires_at <= 0:
            raise ValueError("expires_at must be a positive epoch time")

    def is_active(self, now: float) -> bool:
        return self.expires_at is None or now < self.expires_at


@dataclass(frozen=True)
class Result:
    decision: Decision
    reason: str
    event: Optional[dict] = None     # parsed payload, only when accepted
    event_id: Optional[str] = None

    @property
    def accepted(self) -> bool:
        return self.decision is Decision.ACCEPTED


def sign(secret: bytes, timestamp: int, raw_body: bytes) -> str:
    """Sender-side helper (also used by tests and the demo)."""
    message = str(timestamp).encode("ascii") + b"." + raw_body
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


class DedupStore:
    """Bounded, TTL-expiring set of processed event IDs.

    Eviction is oldest-first when the bound is hit. That trades a small
    replay risk for the oldest IDs against unbounded memory growth; with
    the default bound and TTL this only matters under sustained abuse,
    where the size cap and signature checks have already filtered traffic.
    """

    def __init__(self, ttl_seconds: float, max_entries: int) -> None:
        if ttl_seconds <= 0:
            raise ValueError("dedup ttl must be positive")
        if max_entries < 1:
            raise ValueError("dedup max_entries must be at least 1")
        self._ttl = ttl_seconds
        self._max = max_entries
        self._seen: "OrderedDict[str, float]" = OrderedDict()
        self._lock = threading.Lock()

    def check_and_record(self, event_id: str, now: float) -> bool:
        """Return True if this ID is new (and record it), False if a
        duplicate inside its TTL. Atomic under the lock so two concurrent
        deliveries of the same event cannot both be accepted."""
        with self._lock:
            self._purge(now)
            if event_id in self._seen:
                return False
            self._seen[event_id] = now
            while len(self._seen) > self._max:
                self._seen.popitem(last=False)
            return True

    def _purge(self, now: float) -> None:
        # Entries are insertion-ordered by time, so stop at the first fresh.
        while self._seen:
            oldest_id, seen_at = next(iter(self._seen.items()))
            if now - seen_at < self._ttl:
                break
            del self._seen[oldest_id]

    def __len__(self) -> int:
        with self._lock:
            return len(self._seen)


@dataclass
class WebhookReceiver:
    secrets: Sequence[Secret]
    tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS
    max_payload_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES
    dedup_ttl_seconds: float = DEFAULT_DEDUP_TTL_SECONDS
    dedup_max_entries: int = DEFAULT_DEDUP_MAX_ENTRIES
    clock: Callable[[], float] = field(default=time.time)

    def __post_init__(self) -> None:
        if not self.secrets:
            raise ValueError("at least one signing secret is required")
        if self.tolerance_seconds <= 0:
            raise ValueError("tolerance_seconds must be positive")
        if self.max_payload_bytes < 1:
            raise ValueError("max_payload_bytes must be positive")
        # The dedup memory must outlive the replay window, otherwise an
        # event could be re-accepted while its signature is still fresh.
        if self.dedup_ttl_seconds < self.tolerance_seconds:
            raise ValueError("dedup TTL must be at least the tolerance window")
        self._dedup = DedupStore(self.dedup_ttl_seconds, self.dedup_max_entries)

    # -- public API -------------------------------------------------------

    def receive(
        self, raw_body: bytes, timestamp_header: object, signature_header: object
    ) -> Result:
        now = self.clock()

        if not isinstance(raw_body, (bytes, bytearray)):
            return Result(Decision.MALFORMED, "body is not bytes")
        raw_body = bytes(raw_body)

        if len(raw_body) > self.max_payload_bytes:
            return Result(
                Decision.OVERSIZED,
                f"payload {len(raw_body)} bytes exceeds cap "
                f"{self.max_payload_bytes}",
            )

        timestamp = self._parse_timestamp(timestamp_header)
        if timestamp is None:
            return Result(Decision.MALFORMED, "missing or invalid timestamp header")
        if abs(now - timestamp) > self.tolerance_seconds:
            return Result(
                Decision.STALE_TIMESTAMP,
                f"timestamp outside {self.tolerance_seconds}s tolerance window",
            )

        if not isinstance(signature_header, str) or not signature_header:
            return Result(Decision.BAD_SIGNATURE, "missing signature header")
        if not self._verify(raw_body, timestamp, signature_header.strip().lower(), now):
            return Result(Decision.BAD_SIGNATURE, "signature verification failed")

        # Authenticity is proven; only now is it safe to parse.
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return Result(Decision.MALFORMED, f"invalid JSON body: {exc}")

        problem = self._validate(payload)
        if problem is not None:
            return Result(Decision.MALFORMED, problem)

        event_id = payload["event_id"]
        if not self._dedup.check_and_record(event_id, now):
            return Result(
                Decision.DUPLICATE,
                "event_id already processed within dedup TTL",
                event_id=event_id,
            )
        return Result(Decision.ACCEPTED, "ok", event=payload, event_id=event_id)

    # -- internals --------------------------------------------------------

    @staticmethod
    def _parse_timestamp(header: object) -> Optional[int]:
        if isinstance(header, bool):
            return None
        if isinstance(header, int):
            return header
        if isinstance(header, str):
            text = header.strip()
            # Reject floats/exponents: the signed form is plain epoch digits.
            if text.isdigit() or (text.startswith("-") and text[1:].isdigit()):
                return int(text)
        return None

    def _verify(
        self, raw_body: bytes, timestamp: int, provided_hex: str, now: float
    ) -> bool:
        # Compare against every active secret without early exit, so the
        # response time does not reveal which secret (if any) matched.
        matched = False
        for secret in self.secrets:
            if not secret.is_active(now):
                continue
            expected = sign(secret.value, timestamp, raw_body)
            if hmac.compare_digest(expected, provided_hex):
                matched = True
        return matched

    @staticmethod
    def _validate(payload: object) -> Optional[str]:
        """Return a problem description, or None when the payload is valid."""
        if not isinstance(payload, dict):
            return "payload must be a JSON object"
        for name in ("event_id", "event_type", "job_id", "status"):
            value = payload.get(name)
            if not isinstance(value, str) or not value.strip():
                return f"field {name!r} must be a non-empty string"
        if len(payload["event_id"]) > 128:
            return "field 'event_id' exceeds 128 characters"
        if payload["event_type"] not in ALLOWED_EVENT_TYPES:
            return f"unknown event_type {payload['event_type']!r}"
        if payload["status"] not in ALLOWED_STATUSES:
            return f"unknown status {payload['status']!r}"
        score = payload.get("score")
        if score is not None:
            if isinstance(score, bool) or not isinstance(score, (int, float)):
                return "field 'score' must be a number"
            if not 0.0 <= float(score) <= 100.0:
                return "field 'score' must be within 0..100"
        if "data" in payload and not isinstance(payload["data"], dict):
            return "field 'data' must be an object when present"
        return None
