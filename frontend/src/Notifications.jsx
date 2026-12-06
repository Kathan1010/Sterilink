import { useState } from "react";
import { acknowledgeNotification } from "./api";
import { ROLE_LABELS, fmtTime } from "./format";
import { PageHead } from "./ui";

// Every kind allowed by the notifications table (database/schema.sql).
const KINDS = {
  STERILISATION_REQUEST: { label: "New plan to approve", tone: "info" },
  REVISED_PLAN: { label: "Plan changed", tone: "active" },
  MACHINE_FAILURE: { label: "Machine not working", tone: "bad" },
  MACHINE_RESTORED: { label: "Machine working again", tone: "good" },
  CYCLE_UPCOMING: { label: "Cycle starting soon", tone: "info" },
  CYCLE_DUE: { label: "Check finished cycle", tone: "warn" },
  PLAN_APPROVED: { label: "Plan approved", tone: "good" },
  OPERATION_READY: { label: "Equipment ready", tone: "good" },
  DELAY_ALERT: { label: "May be delayed", tone: "warn" },
  DELAY_CLEARED: { label: "Back on track", tone: "good" },
};

const ROLE_SCOPE = {
  ENT_SCHEDULER:
    "Updates about your operations: when their equipment is ready, may be delayed, or is back on track.",
  STERILISATION_STAFF:
    "What needs your attention: plans to approve, cycles starting soon, cycles to check, machines not working and changed plans.",
};

export default function Notifications({ token, role, items, onChanged }) {
  const [pending, setPending] = useState(null);
  const [error, setError] = useState(null);
  const unread = items.filter((n) => !n.acknowledged_at).length;

  async function ack(id) {
    setPending(id);
    setError(null);
    try {
      await acknowledgeNotification(token, id);
      onChanged();
    } catch (e) {
      setError(e.message);
    } finally {
      setPending(null);
    }
  }

  return (
    <div className="stack-lg enter">
      <PageHead title="Notifications" sub={ROLE_SCOPE[role]}>
        <span className="muted tabular">{unread ? `${unread} unread` : "All caught up"}</span>
      </PageHead>

      {error && (
        <div className="notice notice-bad" role="alert">
          {error}
        </div>
      )}

      <section className="panel flush">
        {items.length === 0 && <p className="empty">No notifications yet.</p>}
        <ul className="notif-list">
          {items.map((n) => {
            const kind = KINDS[n.kind] || { label: n.kind, tone: "neutral" };
            const read = Boolean(n.acknowledged_at);
            return (
              <li key={n.notification_id} className={`notif ${read ? "read" : ""}`}>
                <span className={`notif-dot tone-${kind.tone}`} aria-hidden="true" />
                <div className="notif-main">
                  <div className="notif-meta">
                    <span className="eyebrow">{kind.label}</span>
                    <span className="muted tabular">
                      {role === "ADMIN" && `To ${ROLE_LABELS[n.recipient_role] || n.recipient_role} · `}
                      {fmtTime(n.created_at)}
                    </span>
                  </div>
                  <div className="notif-title">{n.title}</div>
                  <pre className="notif-body">{n.message}</pre>
                </div>
                <div className="notif-side">
                  {read ? (
                    <span className="sub tabular">Seen {fmtTime(n.acknowledged_at)}</span>
                  ) : (
                    <button
                      className="btn btn-secondary btn-sm"
                      disabled={pending === n.notification_id}
                      onClick={() => ack(n.notification_id)}
                    >
                      Acknowledge
                    </button>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      </section>
    </div>
  );
}
