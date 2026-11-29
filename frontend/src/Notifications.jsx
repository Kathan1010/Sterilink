import { acknowledgeNotification } from "./api";
import { fmtTime } from "./format";

const KIND_LABELS = {
  STERILISATION_REQUEST: "Sterilisation request",
  REVISED_PLAN: "Revised plan",
  DELAY_ALERT: "Delay alert",
  DELAY_CLEARED: "Delay cleared",
};

export default function Notifications({ token, role, items, onChanged }) {
  async function ack(id) {
    await acknowledgeNotification(token, id);
    onChanged();
  }

  return (
    <section className="card">
      <h2>Notifications</h2>
      <p className="muted">
        {role === "ENT_SCHEDULER"
          ? "ENT staff are notified only when an operation is at risk of delay."
          : role === "STERILISATION_STAFF"
            ? "New sterilisation requests and every revised plan."
            : "All notifications (admin view)."}
      </p>
      {items.length === 0 && <p className="empty">No notifications.</p>}
      <ul className="notif-list">
        {items.map((n) => (
          <li key={n.notification_id} className={`notif kind-${n.kind.toLowerCase()} ${n.acknowledged_at ? "read" : ""}`}>
            <div className="notif-head">
              <span className="notif-kind">{KIND_LABELS[n.kind] || n.kind}</span>
              <span className="muted">
                {role === "ADMIN" && `to ${n.recipient_role} · `}
                {fmtTime(n.created_at)}
              </span>
            </div>
            <strong>{n.title}</strong>
            <pre className="notif-body">{n.message}</pre>
            {n.acknowledged_at ? (
              <span className="tiny muted">Acknowledged {fmtTime(n.acknowledged_at)}</span>
            ) : (
              <button className="small secondary" onClick={() => ack(n.notification_id)}>
                Acknowledge
              </button>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
