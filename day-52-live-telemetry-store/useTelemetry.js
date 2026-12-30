import { useSyncExternalStore } from "react";

// Whole-snapshot hook: re-renders when any tag changes. Use for the
// status bar (connection state, staleness, gap counter).
export function useTelemetry(store) {
  return useSyncExternalStore(store.subscribe, store.getSnapshot, store.getSnapshot);
}

// Single-tag hook: getSnapshot returns a primitive, so a component
// showing one motor's current re-renders only when that value changes,
// not on every message the gateway sends.
export function useTelemetryValue(store, tag) {
  const getValue = () => store.getSnapshot().values[tag];
  return useSyncExternalStore(store.subscribe, getValue, getValue);
}
