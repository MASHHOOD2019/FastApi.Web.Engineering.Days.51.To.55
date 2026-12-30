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

## Contributors

- **Mashhood Ali** ([@MASHHOOD2019](https://github.com/MASHHOOD2019)) - author and maintainer.

## License

MIT. See [LICENSE](LICENSE).
