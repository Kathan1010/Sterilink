import { useCallback, useEffect, useState } from "react";
import { fetchEvents } from "./api";
import { fmtTime } from "./format";

// Colour + label per event type (append-only history from MongoDB).
const EVENTS = {
  OPERATION_SCHEDULED: { label: "Operation scheduled", color: "#1a73e8" },
  PLAN_SENT: { label: "Plan sent", color: "#1a73e8" },
  CYCLE_STARTED: { label: "Cycle started", color: "#7b1fa2" },
  CYCLE_COMPLETED: { label: "Cycle completed", color: "#188038" },
  CYCLE_FAILED: { label: "Cycle failed", color: "#d93025" },
  AUTOCLAVE_STATUS_CHANGED: { label: "Autoclave status", color: "#5f6368" },
  REPLAN_DECISION: { label: "Replan decision", color: "#b06000" },
  DELAY_ALERT: { label: "Delay alert", color: "#e37400" },
  DELAY_CLEARED: { label: "Delay cleared", color: "#188038" },
  NOTIFICATION_ACK: { label: "Notification acknowledged", color: "#9aa0a6" },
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
          (p.on_time ? " — on time" : " — LATE");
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

export default function EventLog({ token }) {
  const [events, setEvents] = useState([]);
  const [filter, setFilter] = useState("");
  const [error, setError] = useState(null);

  const load = useCallback(() => {
    fetchEvents(token, { eventType: filter || undefined, limit: 200 })
      .then((rows) => { setEvents(rows); setError(null); })
      .catch((e) => setError(e.message));
  }, [token, filter]);

  useEffect(() => {
    load();
    const t = setInterval(load, 10000);
    return () => clearInterval(t);
  }, [load]);

  return (
    <section className="card">
      <div className="section-head">
        <h2>Event log</h2>
        <button className="link-button" onClick={load}>Refresh</button>
      </div>
      <p className="muted">
        Append-only history stored in MongoDB. PostgreSQL holds the current state;
        this is the timeline of everything that happened.
      </p>

      <div className="inline-form" style={{ marginBottom: 14 }}>
        <label>
          Filter
          <select value={filter} onChange={(e) => setFilter(e.target.value)}>
            {FILTERS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </label>
      </div>

      {error && <div className="error">{error}</div>}
      {events.length === 0 && !error && <p className="empty">No events yet.</p>}

      <ul className="notif-list">
        {events.map((e) => {
          const meta = EVENTS[e.event_type] || { label: e.event_type, color: "#9aa0a6" };
          return (
            <li key={e.id} className="notif" style={{ borderLeftColor: meta.color }}>
              <div className="notif-head">
                <span className="notif-kind" style={{ color: meta.color }}>{meta.label}</span>
                <span className="muted">{fmtTime(e.ts)}</span>
              </div>
              <div className="notif-body" style={{ fontFamily: "inherit" }}>{describe(e)}</div>
              <span className="tiny muted">
                {e.operation_id ? `op #${e.operation_id} ` : ""}
                {e.batch_id ? `· batch #${e.batch_id} ` : ""}
                {e.autoclave_id ? `· autoclave ${e.autoclave_id}` : ""}
              </span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
