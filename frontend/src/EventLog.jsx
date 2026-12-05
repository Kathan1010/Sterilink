import { useCallback, useEffect, useState } from "react";
import { fetchEvents } from "./api";
import { fmtTime } from "./format";
import { PageHead } from "./ui";

// Label + tone per event type (append-only history from MongoDB). Tones reuse
// the shared status palette so the log reads like the rest of the app.
const EVENTS = {
  OPERATION_SCHEDULED: { label: "Operation scheduled", tone: "info" },
  PLAN_SENT: { label: "Plan sent", tone: "info" },
  CYCLE_STARTED: { label: "Cycle started", tone: "active" },
  CYCLE_COMPLETED: { label: "Cycle completed", tone: "good" },
  CYCLE_FAILED: { label: "Cycle failed", tone: "bad" },
  AUTOCLAVE_STATUS_CHANGED: { label: "Autoclave status", tone: "neutral" },
  REPLAN_DECISION: { label: "Replan decision", tone: "warn" },
  DELAY_ALERT: { label: "Delay alert", tone: "warn" },
  DELAY_CLEARED: { label: "Delay cleared", tone: "good" },
  NOTIFICATION_ACK: { label: "Notification acknowledged", tone: "neutral" },
};

const FILTERS = [
  ["", "All events"],
  ["OPERATION_SCHEDULED", "Scheduled"],
  ["PLAN_SENT", "Plans"],
  ["CYCLE_STARTED", "Cycle started"],
  ["CYCLE_COMPLETED", "Cycle completed"],
  ["CYCLE_FAILED", "Cycle failed"],
  ["AUTOCLAVE_STATUS_CHANGED", "Autoclave status"],
  ["REPLAN_DECISION", "Replan decisions"],
  ["DELAY_ALERT", "Delay alerts"],
];

// A short human description built from the event's payload.
function describe(e) {
  const p = e.payload || {};
  switch (e.event_type) {
    case "OPERATION_SCHEDULED":
      return `${p.procedure_name} scheduled for ${fmtTime(p.scheduled_start)} · ${p.planning_status}`;
    case "PLAN_SENT":
      return `${p.batch_count} batch(es) booked: ` +
        (p.batches || []).map((b) => `#${b.batch_id} on ${b.autoclave_name}`).join(", ");
    case "CYCLE_STARTED":
      return `Batch #${e.batch_id} started (${p.status})`;
    case "CYCLE_COMPLETED":
      return `Batch #${e.batch_id} completed — load is sterile`;
    case "CYCLE_FAILED":
      return `Batch #${e.batch_id} (${p.procedure_name}): ${p.reason}`;
    case "AUTOCLAVE_STATUS_CHANGED": {
      const s = p.summary || {};
      const tail = s.affected_batches
        ? ` · ${s.rerouted} rerouted, ${s.no_alternative} without alternative`
        : "";
      return `${p.autoclave_name}: ${p.previous_status} → ${p.new_status}${tail}`;
    }
    case "REPLAN_DECISION":
      if (p.outcome === "REROUTED" && p.new) {
        return `Batch #${e.batch_id} (${p.procedure_name}) rerouted to ${p.new.autoclave_name}` +
          (p.on_time ? " — on time" : " — late");
      }
      return `Batch #${e.batch_id} (${p.procedure_name}): no alternative — ${p.reason}`;
    case "DELAY_ALERT":
      return `Operation #${e.operation_id} (${p.procedure_name}) at risk: ${p.reason}`;
    case "DELAY_CLEARED":
      return `Operation #${e.operation_id} (${p.procedure_name}) back on schedule`;
    case "NOTIFICATION_ACK":
      return `Notification #${p.notification_id} acknowledged`;
    default:
      return JSON.stringify(p);
  }
}

function refs(e) {
  return [
    e.operation_id && `Operation #${e.operation_id}`,
    e.batch_id && `Batch #${e.batch_id}`,
    e.autoclave_id && `Autoclave ${e.autoclave_id}`,
  ].filter(Boolean).join(" · ");
}

export default function EventLog({ token }) {
  const [events, setEvents] = useState([]);
  const [filter, setFilter] = useState("");
  const [error, setError] = useState(null);
  const [updated, setUpdated] = useState(null);

  const load = useCallback(() => {
    fetchEvents(token, { eventType: filter || undefined, limit: 200 })
      .then((rows) => { setEvents(rows); setError(null); setUpdated(new Date()); })
      .catch((e) => setError(e.message));
  }, [token, filter]);

  useEffect(() => {
    load();
    const t = setInterval(load, 10000);
    return () => clearInterval(t);
  }, [load]);

  return (
    <div className="stack-lg enter">
      <PageHead
        title="Event log"
        sub="Append-only history stored in MongoDB. PostgreSQL holds the current state; this is the timeline of everything that happened."
      >
        <div className="refresh">
          <span className="muted tabular">Updated {updated ? fmtTime(updated) : "–"}</span>
          <button className="btn btn-ghost btn-sm" onClick={load}>
            Refresh
          </button>
        </div>
      </PageHead>

      {error && (
        <div className="notice notice-bad" role="alert">
          {error}
        </div>
      )}

      <section className="panel flush">
        <div className="panel-head padded">
          <label className="field event-filter">
            <span>Show</span>
            <select value={filter} onChange={(e) => setFilter(e.target.value)}>
              {FILTERS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
          </label>
          <span className="muted tabular">{events.length} {events.length === 1 ? "event" : "events"}</span>
        </div>

        {events.length === 0 && !error && <p className="empty">No events yet.</p>}

        <ul className="notif-list">
          {events.map((e) => {
            const meta = EVENTS[e.event_type] || { label: e.event_type, tone: "neutral" };
            return (
              <li key={e.id} className="notif">
                <span className={`notif-dot tone-${meta.tone}`} aria-hidden="true" />
                <div className="notif-main">
                  <div className="notif-meta">
                    <span className="eyebrow">{meta.label}</span>
                    <span className="muted tabular">{fmtTime(e.ts)}</span>
                  </div>
                  <div className="notif-title">{describe(e)}</div>
                  {refs(e) && <div className="sub tabular">{refs(e)}</div>}
                </div>
              </li>
            );
          })}
        </ul>
      </section>
    </div>
  );
}
