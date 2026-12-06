import { useState } from "react";
import { resetClock, setClockSpeed } from "./api";
import { applyClock, clockAheadMs, useClock, useSimNow } from "./clock";

function fmtClock(ms) {
  return new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function fmtAhead(ms) {
  const min = Math.round(ms / 60000);
  if (min < 60) return `${min} min`;
  const h = Math.floor(min / 60);
  const m = min % 60;
  return m ? `${h} h ${m} min` : `${h} h`;
}

function useClockAction(token) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const run = async (fn) => {
    setBusy(true);
    setError(null);
    try {
      applyClock(await fn(token));
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  return { busy, error, run };
}

// Small shared-speed control in the top bar. Shown only when the backend runs
// in Demo Mode; the speed is stored on the server, so it is the same on every
// signed-in laptop.
export function SimClock({ token }) {
  const clock = useClock();
  const now = useSimNow(5000);
  const { busy, error, run } = useClockAction(token);
  if (!clock?.demo_mode) return null;
  const fast = clock.speed > 1;
  const ahead = clockAheadMs();
  const title = [
    `Demo Mode: shared simulated time ${fast ? `running ${clock.speed}× faster` : "at normal speed"}.`,
    ahead > 60000 ? `${fmtAhead(ahead)} ahead of real time.` : "",
    clock.updated_by ? `Last changed by ${clock.updated_by}.` : "",
    error || "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <div className={`simclock ${fast ? "fast" : ""}`} role="group" aria-label="Demo time speed" title={title}>
      <span className="simclock-time tabular">
        {fast && <span className="simclock-dot" aria-hidden="true" />}
        {fmtClock(now)}
      </span>
      <div className="simclock-seg">
        {clock.speeds.map((s) => (
          <button
            key={s}
            className={`simclock-btn ${clock.speed === s ? "active" : ""}`}
            aria-pressed={clock.speed === s}
            disabled={busy || clock.speed === s}
            onClick={() => run((t) => setClockSpeed(t, s))}
          >
            {s}×
          </button>
        ))}
      </div>
    </div>
  );
}

// Thin strip under the top bar while time is accelerated, with a one-click
// way back to 1×, and a reset to real time once a demo is over.
export function SimClockBanner({ token }) {
  const clock = useClock();
  useSimNow(5000);
  const { busy, error, run } = useClockAction(token);
  if (!clock?.demo_mode) return null;
  const fast = clock.speed > 1;
  const ahead = clockAheadMs();
  if (!fast && ahead < 60000) return null;
  return (
    <div className={`simclock-banner ${fast ? "fast" : ""}`} role="status">
      <div className="simclock-banner-inner">
        {fast ? (
          <span>
            <strong>Demo time is running {clock.speed}× faster</strong> for everyone signed in: a 30-minute cycle takes{" "}
            {Math.round((30 * 60) / clock.speed)} seconds. Stored durations are unchanged and cycles still need staff to
            mark them completed.
          </span>
        ) : (
          <span>Demo time is {fmtAhead(ahead)} ahead of real time.</span>
        )}
        {error && <span className="text-bad">{error}</span>}
        {fast ? (
          <button className="btn btn-secondary btn-sm" disabled={busy} onClick={() => run((t) => setClockSpeed(t, 1))}>
            Back to 1×
          </button>
        ) : (
          <button className="btn btn-ghost btn-sm" disabled={busy} onClick={() => run(resetClock)}>
            Reset to real time
          </button>
        )}
      </div>
    </div>
  );
}

// Progress of a running cycle against the shared clock.
export function CycleProgress({ start, end, label = true }) {
  const now = useSimNow(5000);
  const s = new Date(start).getTime();
  const e = new Date(end).getTime();
  const pct = e > s ? Math.min(1, Math.max(0, (now - s) / (e - s))) : 1;
  const left = Math.max(0, Math.ceil((e - now) / 60000));
  return (
    <div className="cycle-progress">
      <div
        className={`cycle-bar ${pct >= 1 ? "done" : ""}`}
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(pct * 100)}
      >
        <span style={{ width: `${pct * 100}%` }} />
      </div>
      {label && (
        <span className={`sub tabular ${pct >= 1 ? "text-warn" : ""}`}>
          {pct >= 1 ? "Cycle time elapsed: awaiting staff check" : `${left} min left`}
        </span>
      )}
    </div>
  );
}
