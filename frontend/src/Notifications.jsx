import { useState } from "react";
import { markAllNotificationsRead, markNotificationRead } from "./api";
import { kindInfo } from "./alerts";
import { ROLE_LABELS, fmtTime } from "./format";
import { PageHead } from "./ui";

const ROLE_SCOPE = {
  ENT_SCHEDULER:
    "Updates about your operations: when their equipment is ready, may be delayed, or is back on track.",
  STERILISATION_STAFF:
    "What needs your attention: plans to approve, cycles starting soon, cycles to check, machines not working and changed plans.",
};

export default function Notifications({ token, role, items, unread, live, onChanged }) {
  const [pending, setPending] = useState(null);
  const [error, setError] = useState(null);
  async function run(id, action) {
    setPending(id);
    setError(null);
    try {
      await action();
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
        <div className="refresh">
          <span className="muted tabular" title={live ? "New notifications appear as they happen" : "Reconnecting"}>
            <span className={`live-dot ${live ? "on" : ""}`} aria-hidden="true" />
            {live ? "Live" : "Reconnecting…"} · {unread ? `${unread} unread` : "All caught up"}
          </span>
          {unread > 0 && (
            <button
              className="btn btn-ghost btn-sm"
              disabled={pending !== null}
              onClick={() => run("all", () => markAllNotificationsRead(token))}
            >
              Mark all as read
            </button>
          )}
        </div>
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
            const kind = kindInfo(n.kind);
            const read = Boolean(n.read);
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
                    <span className="sub tabular">Read {fmtTime(n.read_at)}</span>
                  ) : (
                    <button
                      className="btn btn-secondary btn-sm"
                      disabled={pending !== null}
                      onClick={() => run(n.notification_id, () => markNotificationRead(token, n.notification_id))}
                    >
                      Mark as read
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
