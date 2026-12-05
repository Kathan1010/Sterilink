import { useState } from "react";
import { acknowledgeNotification } from "./api";
import { ROLE_LABELS, fmtTime } from "./format";
import { PageHead } from "./ui";

// Every kind allowed by the notifications table (database/schema.sql).
const KINDS = {
  STERILISATION_REQUEST: { label: "Sterilisation request", tone: "info" },
  REVISED_PLAN: { label: "Revised plan", tone: "active" },
  DELAY_ALERT: { label: "Delay alert", tone: "warn" },
  DELAY_CLEARED: { label: "Delay cleared", tone: "good" },
};

const ROLE_SCOPE = {
  ENT_SCHEDULER: "You're only notified when an operation is at risk of delay, and when that clears.",
  STERILISATION_STAFF: "New sterilisation requests and every revised plan land here.",
  ADMIN: "Every notification, for every role.",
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
