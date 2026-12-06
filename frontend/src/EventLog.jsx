import { useCallback, useEffect, useState } from "react";
import { fetchAudit } from "./api";
import { ROLE_LABELS, fmtDateTime, fmtTime, localToIso } from "./format";
import { PageHead } from "./ui";

// Label + tone per audit event type. Tones reuse the shared status palette.
const EVENTS = {
  OPERATION_SCHEDULED: { label: "Operation scheduled", tone: "info" },
  PLAN_GENERATED: { label: "Plan proposed", tone: "info" },
  PLANNING_FAILED: { label: "Planning failed", tone: "bad" },
  PLAN_APPROVED: { label: "Plan approved", tone: "good" },
  BATCH_REASSIGNED: { label: "Batch reassigned", tone: "info" },
  CYCLE_STARTED: { label: "Cycle started", tone: "active" },
  CYCLE_COMPLETED: { label: "Cycle completed", tone: "good" },
  CYCLE_FAILED: { label: "Cycle failed", tone: "bad" },
  CYCLE_DUE: { label: "Cycle due for check", tone: "warn" },
  CLOCK_SPEED_CHANGED: { label: "Demo time speed changed", tone: "info" },
  CLOCK_RESET: { label: "Demo time reset", tone: "neutral" },
  MACHINE_FAILED: { label: "Machine failure", tone: "bad" },
  MACHINE_MAINTENANCE: { label: "Machine maintenance", tone: "neutral" },
  MACHINE_RESTORED: { label: "Machine restored", tone: "good" },
  BATCH_REROUTED: { label: "Batch rerouted", tone: "warn" },
  NO_ALTERNATIVE: { label: "No alternative", tone: "bad" },
  OPERATION_STATUS_CHANGED: { label: "Status change", tone: "neutral" },
  MASTER_DATA_CREATED: { label: "Master data added", tone: "info" },
  MASTER_DATA_UPDATED: { label: "Master data edited", tone: "info" },
  MASTER_DATA_DEACTIVATED: { label: "Deactivated", tone: "neutral" },
  MASTER_DATA_REACTIVATED: { label: "Reactivated", tone: "good" },
};

const GROUPS = [
  ["", "All events"],
  ["PLAN_APPROVED", "Plan approvals"],
  ["CYCLE_STARTED", "Cycle starts"],
  ["CYCLE_COMPLETED", "Cycle completions"],
  ["CYCLE_FAILED", "Cycle failures"],
  ["MACHINE_FAILED", "Machine failures"],
  ["MACHINE_RESTORED", "Machine restores"],
  ["BATCH_REROUTED", "Rerouting"],
  ["BATCH_REASSIGNED", "Reassignments"],
  ["OPERATION_STATUS_CHANGED", "Status changes"],
  ["OPERATION_SCHEDULED", "Scheduling"],
];

const ENTITIES = [
  ["", "Any record"],
  ["operation", "Operations"],
  ["batch", "Batches"],
  ["autoclave", "Autoclaves"],
  ["user", "Users"],
  ["equipment", "Equipment"],
  ["procedure", "Procedures"],
  ["process", "Processes"],
];

function refs(e) {
  return [
    e.operation_id && `Operation #${e.operation_id}`,
    e.batch_id && `Batch #${e.batch_id}`,
    e.autoclave_id && `Autoclave ${e.autoclave_id}`,
  ]
    .filter(Boolean)
    .join(" · ");
}

function actor(e) {
  if (!e.actor_username) return "System";
  return `${e.actor_username} (${ROLE_LABELS[e.actor_role] || e.actor_role})`;
}

// Previous and updated values. Master-data edits list every changed field;
// other events show their status (and approval) transition when they have one.
function changeLines(e) {
  const c = e.changes;
  if (!c || typeof c !== "object") return [];
  if (String(e.event_type).startsWith("MASTER_DATA_UPDATED")) {
    return Object.entries(c).map(([k, v]) =>
      v && typeof v === "object" && "from" in v ? `${k}: ${fmt(v.from)} → ${fmt(v.to)}` : `${k}: ${fmt(v)}`,
    );
  }
  return Object.entries(c)
    .filter(([, v]) => v && typeof v === "object" && "from" in v && "to" in v && typeof v.to !== "object")
    .map(([k, v]) => `${(k[0].toUpperCase() + k.slice(1)).replace(/_/g, " ")}: ${fmt(v.from)} → ${fmt(v.to)}`);
}

function fmt(v) {
  if (v === null || v === undefined) return "–";
  if (typeof v === "object") return Object.entries(v).map(([k, q]) => `${q}× ${k}`).join(", ") || "none";
  return String(v);
}

// Admin: the audit trail from PostgreSQL. Every entry is written in the same
// transaction as the change it records, so the history matches the data.
export default function EventLog({ token }) {
  const [events, setEvents] = useState([]);
  const [eventType, setEventType] = useState("");
  const [entityType, setEntityType] = useState("");
  const [q, setQ] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [error, setError] = useState(null);
  const [updated, setUpdated] = useState(null);

  const load = useCallback(() => {
    fetchAudit(token, {
      eventType,
      entityType,
      q: q.trim(),
      dateFrom: dateFrom ? localToIso(dateFrom) : "",
      dateTo: dateTo ? localToIso(dateTo) : "",
      limit: 300,
    })
      .then((rows) => {
        setEvents(rows);
        setError(null);
        setUpdated(new Date());
      })
      .catch((e) => setError(e.message));
  }, [token, eventType, entityType, q, dateFrom, dateTo]);

  useEffect(() => {
    const t0 = setTimeout(load, 200);
    const t = setInterval(load, 10000);
    return () => {
      clearTimeout(t0);
      clearInterval(t);
    };
  }, [load]);

  return (
    <div className="stack-lg enter">
      <PageHead
        title="Event logs"
        sub="The audit trail: who did what, and when. It is written in the same database transaction as each change and can't be edited or deleted."
      >
        <div className="refresh">
          <span className="muted tabular">Updated {updated ? fmtTime(updated) : "–"}</span>
          <button className="btn btn-ghost btn-sm" onClick={load}>
            Refresh
          </button>
        </div>
      </PageHead>

      <section className="panel">
        <div className="filter-row">
          <label className="field">
            <span>Search</span>
            <input type="search" value={q} placeholder="Text in the event" onChange={(e) => setQ(e.target.value)} />
          </label>
          <label className="field">
            <span>Event</span>
            <select value={eventType} onChange={(e) => setEventType(e.target.value)}>
              {GROUPS.map(([v, l]) => (
                <option key={v} value={v}>
                  {l}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>Record</span>
            <select value={entityType} onChange={(e) => setEntityType(e.target.value)}>
              {ENTITIES.map(([v, l]) => (
                <option key={v} value={v}>
                  {l}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>From</span>
            <input type="datetime-local" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} />
          </label>
          <label className="field">
            <span>To</span>
            <input type="datetime-local" value={dateTo} onChange={(e) => setDateTo(e.target.value)} />
          </label>
        </div>
      </section>

      {error && (
        <div className="notice notice-bad" role="alert">
          {error}
        </div>
      )}

      <section className="panel flush">
        <div className="panel-head padded">
          <h2>History</h2>
          <span className="muted tabular">
            {events.length} {events.length === 1 ? "event" : "events"}
            {events.length >= 300 ? " (latest 300)" : ""}
          </span>
        </div>

        {events.length === 0 && !error && <p className="empty">No events match.</p>}

        <ul className="notif-list">
          {events.map((e) => {
            const meta = EVENTS[e.event_type] || { label: e.event_type, tone: "neutral" };
            const lines = changeLines(e);
            return (
              <li key={e.audit_id} className="notif">
                <span className={`notif-dot tone-${meta.tone}`} aria-hidden="true" />
                <div className="notif-main">
                  <div className="notif-meta">
                    <span className="eyebrow">{meta.label}</span>
                    <span className="muted tabular">
                      {fmtDateTime(e.occurred_at)} · {actor(e)}
                    </span>
                  </div>
                  <div className="notif-title">{e.summary}</div>
                  {lines.map((l) => (
                    <div key={l} className="sub tabular">
                      {l}
                    </div>
                  ))}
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
