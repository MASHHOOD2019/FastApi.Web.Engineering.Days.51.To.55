// Live telemetry store for plant dashboards.
//
// One shared connection feeds every component on the page. The store lives
// outside React and exposes the subscribe/getSnapshot pair that
// useSyncExternalStore expects, so concurrent rendering can never tear:
// every component reads the same immutable snapshot, and getSnapshot
// returns the identical object until something actually changes.
//
// Transport is injected: connect(onMessage, onClose) must return a close
// function. Messages are { seq, tag, value, ts } with a monotonically
// increasing seq from the gateway. Clock, timers and RNG are injected so
// reconnect backoff and staleness are deterministic under test.

const STATUSES = new Set(["idle", "connecting", "open", "stale", "reconnecting", "failed", "closed"]);

function validateOptions(o) {
  if (typeof o.connect !== "function") throw new TypeError("connect must be a function");
  for (const [name, v, min] of [
    ["staleMs", o.staleMs, 1],
    ["baseBackoffMs", o.baseBackoffMs, 1],
    ["maxBackoffMs", o.maxBackoffMs, 1],
    ["maxReconnects", o.maxReconnects, 0],
    ["maxTags", o.maxTags, 1],
  ]) {
    if (!Number.isFinite(v) || v < min) throw new RangeError(`${name} must be >= ${min}`);
  }
  if (o.maxBackoffMs < o.baseBackoffMs) throw new RangeError("maxBackoffMs < baseBackoffMs");
}

export function createTelemetryStore(options = {}) {
  const opts = {
    staleMs: 5000,
    baseBackoffMs: 500,
    maxBackoffMs: 30000,
    maxReconnects: 8,
    maxTags: 512,
    now: () => Date.now(),
    setTimer: (fn, ms) => setTimeout(fn, ms),
    clearTimer: (id) => clearTimeout(id),
    rng: Math.random,
    onResyncNeeded: null,
    ...options,
  };
  validateOptions(opts);

  const listeners = new Set();
  let closeTransport = null;
  let reconnectTimer = null;
  let reconnectAttempts = 0;
  let generation = 0; // invalidates callbacks from a dead connection

  let snapshot = freeze({
    status: "idle",
    values: Object.freeze({}),
    lastSeq: -1,
    lastMessageAt: null,
    gaps: 0,
    dropped: 0,
    reconnectAttempts: 0,
  });

  function freeze(s) {
    if (!STATUSES.has(s.status)) throw new Error(`bad status ${s.status}`);
    return Object.freeze(s);
  }

  function publish(patch) {
    snapshot = freeze({ ...snapshot, ...patch });
    for (const listener of [...listeners]) listener();
  }

  function openConnection() {
    const gen = ++generation;
    publish({ status: reconnectAttempts > 0 ? "reconnecting" : "connecting" });
    let close;
    try {
      close = opts.connect(
        (msg) => { if (gen === generation) onMessage(msg); },
        () => { if (gen === generation) onClose(); },
      );
    } catch {
      onClose();
      return;
    }
    if (typeof close !== "function") throw new TypeError("connect must return a close function");
    closeTransport = close;
    // A transport that delivers synchronously inside connect() has already
    // moved us to "open"; only claim "open" if still connecting.
    if (snapshot.status === "connecting" || snapshot.status === "reconnecting") {
      publish({ status: "open" });
    }
  }

  function onMessage(msg) {
    if (!isValidMessage(msg)) {
      publish({ dropped: snapshot.dropped + 1 });
      return;
    }
    if (msg.seq <= snapshot.lastSeq) {
      // Duplicate or out-of-order replay after a reconnect: not a change,
      // so the snapshot identity (and React) stays untouched apart from
      // the drop counter the operator can audit.
      publish({ dropped: snapshot.dropped + 1 });
      return;
    }
    const prevSeq = snapshot.lastSeq;
    const gap = prevSeq >= 0 && msg.seq > prevSeq + 1;
    const known = Object.hasOwn(snapshot.values, msg.tag);
    if (!known && Object.keys(snapshot.values).length >= opts.maxTags) {
      publish({ dropped: snapshot.dropped + 1, lastSeq: msg.seq });
      return;
    }
    reconnectAttempts = 0;
    publish({
      status: "open",
      values: Object.freeze({ ...snapshot.values, [msg.tag]: msg.value }),
      lastSeq: msg.seq,
      lastMessageAt: opts.now(),
      gaps: snapshot.gaps + (gap ? 1 : 0),
      reconnectAttempts: 0,
    });
    if (gap && opts.onResyncNeeded) {
      opts.onResyncNeeded({ expected: prevSeq + 1, received: msg.seq });
    }
  }

  function isValidMessage(msg) {
    return (
      msg !== null && typeof msg === "object" &&
      Number.isSafeInteger(msg.seq) && msg.seq >= 0 &&
      typeof msg.tag === "string" && msg.tag.length > 0 && msg.tag.length <= 128 &&
      typeof msg.value === "number" && Number.isFinite(msg.value)
    );
  }

  function onClose() {
    closeTransport = null;
    if (listeners.size === 0) return; // deliberate shutdown, not a failure
    if (reconnectAttempts >= opts.maxReconnects) {
      publish({ status: "failed", reconnectAttempts });
      return;
    }
    reconnectAttempts += 1;
    const ceiling = Math.min(opts.maxBackoffMs, opts.baseBackoffMs * 2 ** (reconnectAttempts - 1));
    const delay = Math.floor(opts.rng() * ceiling); // full jitter
    publish({ status: "reconnecting", reconnectAttempts });
    reconnectTimer = opts.setTimer(() => {
      reconnectTimer = null;
      if (listeners.size > 0) openConnection();
    }, delay);
  }

  function shutdown() {
    generation += 1;
    if (reconnectTimer !== null) {
      opts.clearTimer(reconnectTimer);
      reconnectTimer = null;
    }
    if (closeTransport) {
      const close = closeTransport;
      closeTransport = null;
      close();
    }
    reconnectAttempts = 0;
    snapshot = freeze({ ...snapshot, status: "closed", reconnectAttempts: 0 });
  }

  return {
    subscribe(listener) {
      if (typeof listener !== "function") throw new TypeError("listener must be a function");
      const wasEmpty = listeners.size === 0;
      listeners.add(listener);
      if (wasEmpty) openConnection();
      let active = true;
      return () => {
        if (!active) return;
        active = false;
        listeners.delete(listener);
        if (listeners.size === 0) shutdown();
      };
    },
    getSnapshot() {
      return snapshot;
    },
    // Call from a 1s UI tick: a silent gateway must read as STALE on the
    // board, never as a healthy frozen value.
    checkStale() {
      if (snapshot.status !== "open" || snapshot.lastMessageAt === null) return false;
      if (opts.now() - snapshot.lastMessageAt <= opts.staleMs) return false;
      publish({ status: "stale" });
      return true;
    },
  };
}
