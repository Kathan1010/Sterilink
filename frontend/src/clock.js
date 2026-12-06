// The shared simulation clock, as served by the backend (GET /clock).
//
// The backend owns the time: every client re-reads it every few seconds, so a
// speed change made on one laptop shows on all of them. Between readings the
// browser only extrapolates (simulated time + elapsed * speed) to keep
// countdowns smooth; it never decides the time itself.
import { useEffect, useState, useSyncExternalStore } from "react";
import { fetchClock } from "./api";

const SYNC_MS = 3000;

let state = null; // last /clock response
let simAtSync = 0; // simulated epoch ms at the moment of the reading
let realAtSync = 0; // server real epoch ms at the moment of the reading
let syncedAt = 0; // performance.now() at the moment of the reading
const listeners = new Set();

function emit() {
  listeners.forEach((l) => l());
}

export function applyClock(s, sentAt = performance.now()) {
  const receivedAt = performance.now();
  // The server read its clock roughly halfway through the request.
  syncedAt = (sentAt + receivedAt) / 2;
  simAtSync = new Date(s.sim_now).getTime();
  realAtSync = new Date(s.real_now).getTime();
  state = s;
  emit();
}

async function sync(token) {
  const sentAt = performance.now();
  const s = await fetchClock(token);
  applyClock(s, sentAt);
}

// Current workflow time in epoch ms (simulated in Demo Mode, real otherwise).
export function clockNow() {
  if (!state) return Date.now();
  return simAtSync + (performance.now() - syncedAt) * state.speed;
}

// How far simulated time is ahead of the server's real time, in ms.
export function clockAheadMs() {
  if (!state) return 0;
  const elapsed = performance.now() - syncedAt;
  return simAtSync + elapsed * state.speed - (realAtSync + elapsed);
}

export function clockSpeed() {
  return state?.speed ?? 1;
}

// Keeps the shared clock in sync while a user is signed in.
export function useClockSync(token) {
  useEffect(() => {
    let stopped = false;
    const tick = () => sync(token).catch(() => {});
    tick();
    const t = setInterval(() => !stopped && tick(), SYNC_MS);
    const onFocus = () => tick();
    window.addEventListener("focus", onFocus);
    return () => {
      stopped = true;
      clearInterval(t);
      window.removeEventListener("focus", onFocus);
    };
  }, [token]);
}

function subscribe(l) {
  listeners.add(l);
  return () => listeners.delete(l);
}

export function useClock() {
  return useSyncExternalStore(subscribe, () => state);
}

// Re-renders every `ms` (faster while time is accelerated) with the current
// workflow time.
export function useSimNow(ms = 5000) {
  const clock = useClock();
  const speed = clock?.speed ?? 1;
  const every = speed > 1 ? Math.min(ms, 500) : ms;
  const [now, setNow] = useState(clockNow);
  useEffect(() => {
    const tick = () => setNow(clockNow());
    const t0 = setTimeout(tick, 0); // pick up a new reading straight away
    const t = setInterval(tick, every);
    return () => {
      clearTimeout(t0);
      clearInterval(t);
    };
  }, [every, clock]);
  return now;
}

// Data refresh interval: at 100x, 10 real seconds would be ~17 simulated
// minutes, so pages re-read the server more often.
export function usePollMs(base) {
  const speed = useClock()?.speed ?? 1;
  return speed > 1 ? Math.min(base, 2000) : base;
}
