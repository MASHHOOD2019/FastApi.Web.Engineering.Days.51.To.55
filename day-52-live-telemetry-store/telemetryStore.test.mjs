import { test } from "node:test";
import assert from "node:assert/strict";
import { createTelemetryStore } from "./telemetryStore.mjs";

function fakeTransport() {
  const t = { connects: 0, closes: 0, onMessage: null, onClose: null };
  t.connect = (onMessage, onClose) => {
    t.connects += 1;
    t.onMessage = onMessage;
    t.onClose = onClose;
    return () => { t.closes += 1; };
  };
  return t;
}

function fakeClock(start = 1000) {
  const c = { t: start, timers: [] };
  c.now = () => c.t;
  c.setTimer = (fn, ms) => { const id = { fn, ms, cleared: false }; c.timers.push(id); return id; };
  c.clearTimer = (id) => { id.cleared = true; };
  c.fireNext = () => { const id = c.timers.shift(); if (id && !id.cleared) id.fn(); };
  return c;
}

test("first subscriber connects, last unsubscribe closes exactly once", () => {
  const t = fakeTransport();
  const store = createTelemetryStore({ connect: t.connect });
  const un1 = store.subscribe(() => {});
  const un2 = store.subscribe(() => {});
  assert.equal(t.connects, 1);
  assert.equal(store.getSnapshot().status, "open");
  un1();
  assert.equal(t.closes, 0);
  un2();
  un2(); // idempotent
  assert.equal(t.closes, 1);
  assert.equal(store.getSnapshot().status, "closed");
});

test("getSnapshot identity is stable until a real change", () => {
  const t = fakeTransport();
  const store = createTelemetryStore({ connect: t.connect });
  store.subscribe(() => {});
  const a = store.getSnapshot();
  assert.equal(store.getSnapshot(), a);
  t.onMessage({ seq: 1, tag: "motor.current", value: 42 });
  const b = store.getSnapshot();
  assert.notEqual(b, a);
  assert.equal(b.values["motor.current"], 42);
  assert.ok(Object.isFrozen(b) && Object.isFrozen(b.values));
});

test("duplicate and out-of-order sequences are dropped, values kept", () => {
  const t = fakeTransport();
  const store = createTelemetryStore({ connect: t.connect });
  store.subscribe(() => {});
  t.onMessage({ seq: 5, tag: "temp", value: 80 });
  t.onMessage({ seq: 5, tag: "temp", value: 999 }); // replay
  t.onMessage({ seq: 3, tag: "temp", value: 1 }); // out of order
  const s = store.getSnapshot();
  assert.equal(s.values.temp, 80);
  assert.equal(s.dropped, 2);
  assert.equal(s.lastSeq, 5);
});

test("sequence gap is counted and requests a resync", () => {
  const t = fakeTransport();
  const resyncs = [];
  const store = createTelemetryStore({ connect: t.connect, onResyncNeeded: (g) => resyncs.push(g) });
  store.subscribe(() => {});
  t.onMessage({ seq: 1, tag: "a", value: 1 });
  t.onMessage({ seq: 4, tag: "a", value: 2 });
  assert.equal(store.getSnapshot().gaps, 1);
  assert.deepEqual(resyncs, [{ expected: 2, received: 4 }]);
});

test("invalid messages never reach the snapshot values", () => {
  const t = fakeTransport();
  const store = createTelemetryStore({ connect: t.connect });
  store.subscribe(() => {});
  for (const bad of [null, {}, { seq: -1, tag: "x", value: 1 }, { seq: 1, tag: "", value: 1 },
                     { seq: 1, tag: "x", value: NaN }, { seq: 1.5, tag: "x", value: 1 }]) {
    t.onMessage(bad);
  }
  const s = store.getSnapshot();
  assert.deepEqual(s.values, {});
  assert.equal(s.dropped, 6);
});

test("reconnect uses full-jitter exponential backoff, then recovers", () => {
  const t = fakeTransport();
  const clock = fakeClock();
  const store = createTelemetryStore({
    connect: t.connect, now: clock.now, setTimer: clock.setTimer,
    clearTimer: clock.clearTimer, rng: () => 0.5, baseBackoffMs: 1000, maxBackoffMs: 10000,
  });
  store.subscribe(() => {});
  t.onClose();
  assert.equal(store.getSnapshot().status, "reconnecting");
  assert.equal(clock.timers[0].ms, 500); // 0.5 * 1000
  clock.fireNext();
  assert.equal(t.connects, 2);
  t.onClose();
  assert.equal(clock.timers[0].ms, 1000); // 0.5 * 2000
  clock.fireNext();
  t.onMessage({ seq: 1, tag: "a", value: 1 });
  assert.equal(store.getSnapshot().status, "open");
  assert.equal(store.getSnapshot().reconnectAttempts, 0);
});

test("reconnect budget exhausts into a visible failed state", () => {
  const t = fakeTransport();
  const clock = fakeClock();
  const store = createTelemetryStore({
    connect: t.connect, now: clock.now, setTimer: clock.setTimer,
    clearTimer: clock.clearTimer, rng: () => 0, maxReconnects: 2,
  });
  store.subscribe(() => {});
  t.onClose(); clock.fireNext();
  t.onClose(); clock.fireNext();
  t.onClose();
  assert.equal(store.getSnapshot().status, "failed");
  assert.equal(t.connects, 3);
});

test("silence past staleMs flips open to stale, next message recovers", () => {
  const t = fakeTransport();
  const clock = fakeClock(10000);
  const store = createTelemetryStore({ connect: t.connect, now: clock.now, staleMs: 5000 });
  store.subscribe(() => {});
  t.onMessage({ seq: 1, tag: "a", value: 1 });
  clock.t += 5000;
  assert.equal(store.checkStale(), false); // boundary: not yet stale
  clock.t += 1;
  assert.equal(store.checkStale(), true);
  assert.equal(store.getSnapshot().status, "stale");
  t.onMessage({ seq: 2, tag: "a", value: 2 });
  assert.equal(store.getSnapshot().status, "open");
});

test("unsubscribe during reconnect backoff cancels the pending reconnect", () => {
  const t = fakeTransport();
  const clock = fakeClock();
  const store = createTelemetryStore({
    connect: t.connect, now: clock.now, setTimer: clock.setTimer, clearTimer: clock.clearTimer,
  });
  const un = store.subscribe(() => {});
  t.onClose();
  un();
  assert.equal(clock.timers[0].cleared, true);
  clock.fireNext();
  assert.equal(t.connects, 1);
});

test("callbacks from a dead connection generation are ignored", () => {
  const t = fakeTransport();
  const store = createTelemetryStore({ connect: t.connect });
  const un = store.subscribe(() => {});
  const deadOnMessage = t.onMessage;
  un();
  store.subscribe(() => {}); // new connection, new generation
  deadOnMessage({ seq: 99, tag: "ghost", value: 1 });
  assert.equal(store.getSnapshot().values.ghost, undefined);
});

test("tag capacity bound rejects new tags but keeps updating known ones", () => {
  const t = fakeTransport();
  const store = createTelemetryStore({ connect: t.connect, maxTags: 2 });
  store.subscribe(() => {});
  t.onMessage({ seq: 1, tag: "a", value: 1 });
  t.onMessage({ seq: 2, tag: "b", value: 2 });
  t.onMessage({ seq: 3, tag: "c", value: 3 });
  t.onMessage({ seq: 4, tag: "a", value: 10 });
  const s = store.getSnapshot();
  assert.deepEqual(Object.keys(s.values).sort(), ["a", "b"]);
  assert.equal(s.values.a, 10);
  assert.equal(s.dropped, 1);
});

test("invalid options are rejected at construction", () => {
  assert.throws(() => createTelemetryStore({}), TypeError);
  assert.throws(() => createTelemetryStore({ connect: () => () => {}, staleMs: 0 }), RangeError);
  assert.throws(
    () => createTelemetryStore({ connect: () => () => {}, baseBackoffMs: 5000, maxBackoffMs: 100 }),
    RangeError,
  );
});
