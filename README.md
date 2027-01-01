# FastAPI and React Web Engineering - Days 51 to 55

FastAPI and React product engineering for sellable industrial web tools: idempotent APIs, resilient client state, tested end to end.

## Day 52: Live Telemetry Store (React)

[`day-52-live-telemetry-store/`](day-52-live-telemetry-store/) - a plant
dashboard where every widget opens its own socket and keeps its own copy
of the values will eventually show two different truths on one screen.
This store owns one shared connection outside React and exposes the
subscribe/getSnapshot pair `useSyncExternalStore` expects.

Research basis: React's external-store hook exists to prevent tearing
under concurrent rendering; getSnapshot must return a cached, identical
object until data changes, the connection should open on the first
subscriber and close on the last, and reconnection needs backoff with
sequence-based resync. Sources:
https://tidewave.net/blog/usesyncexternalstore-subscribing-to-external-data-sources-safely
and https://www.real-time-websocket.com/frontend-real-time-state-hooks-ui-patterns/react-websocket-custom-hooks/react-websocket-with-usesyncexternalstore/

Design: immutable frozen snapshots with stable identity, reference-counted
connection lifecycle, sequence deduplication with gap counting and a
resync callback, message validation at the boundary, full-jitter
exponential reconnect backoff with a bounded budget that ends in a
visible `failed` state, staleness detection so a silent gateway reads
STALE instead of healthy, a tag capacity bound, and generation checks so
callbacks from a dead connection cannot write into the new one. Clock,
timers, RNG and transport are injected, so every behaviour is
deterministic under test. `useTelemetryValue` selects a single tag as a
primitive, so one motor's widget does not re-render on every message.

Tests: 12/12 node:test cases pass.

```bash
cd day-52-live-telemetry-store
node --test
```

![Day 52 actual test output](docs/screenshots/day-52-output.svg)

## Day 54: Signed Webhook Receiver (FastAPI)

[`day-54-signed-webhook-receiver/`](day-54-signed-webhook-receiver/) - A signed webhook receiver for a client-facing AI evaluation service that accepts job-completion events from external systems. It proves each delivery really came from the sender, was not altered or replayed, and is processed only once even when the sender retries.

Research basis: Industry practice signs the exact raw request bytes, never re-serialised JSON, using HMAC-SHA256 over "timestamp.raw_body" so authenticity and freshness are bound together. A 300 second (5 minute) timestamp tolerance is the common default for replay protection, matching Stripe-style receivers and the Standard Webhooks guidance. Signatures must be compared in constant time, and receivers should accept a current plus previous secret during a rotation overlap window so secrets can change with zero downtime. Because legitimate senders retry after network timeouts, handlers must be idempotent on the event ID, and body size should be bounded before parsing. Sources: https://404human.dev/posts/webhook-security-best-practices/ and https://opencontroller.lyzr.com/blog/secure-ai-governance-webhooks-with-hmac-signatures

Design: The core is pure standard-library Python with an injectable clock, and the FastAPI layer is a thin guarded adapter that only reads raw bytes, pulls headers and maps decisions to HTTP status codes (202 accepted, 200 duplicate, 401 bad signature or stale, 413 oversized, 400 malformed). Checks run cheapest and safest first: size cap, timestamp window, constant-time HMAC against every active secret without early exit, and only then JSON parsing and field validation, so unauthenticated bytes are never parsed. Each secret can carry an expiry, which bounds how long a previous secret stays valid during rotation. Event IDs are deduplicated in a thread-safe store with a TTL that is enforced to outlive the replay window, plus a hard entry bound so memory cannot grow without limit. Every outcome is a clear decision enum with a human-readable reason, which makes rejection logging and client debugging straightforward without leaking which check an attacker failed beyond the status class.

Tests: 23/23 unittest cases pass, covering valid delivery, duplicate acknowledgement, tampered body, unknown and missing signatures, stale and future timestamps, the exact window edge, previous-secret acceptance during rotation and rejection after expiry, oversized and exactly-at-cap payloads, malformed JSON and fields, score range validation, dedup TTL expiry, the bounded dedup store, and constructor validation.

```bash
cd day-54-signed-webhook-receiver
python3 -m unittest -v
python3 main.py
```

![Day 54 actual test output](docs/screenshots/day-54-output.svg)

## Contributors

- **Mashhood Ali** ([@MASHHOOD2019](https://github.com/MASHHOOD2019)) - author and maintainer.

## License

MIT. See [LICENSE](LICENSE).
