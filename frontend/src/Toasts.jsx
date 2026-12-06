import { useEffect, useRef } from "react";
import { kindInfo, popupText } from "./alerts";
import { fmtTime } from "./format";

const SHOW_MS = 8000;

// In-app pop-ups for newly arrived notifications. They close by themselves;
// the notification stays in the notification centre.
export default function Toasts({ items, onDismiss, onOpen }) {
  if (items.length === 0) return null;
  return (
    <div className="toast-stack" role="region" aria-label="New notifications" aria-live="polite">
      {items.map((n) => (
        <Toast key={n.notification_id} n={n} onDismiss={onDismiss} onOpen={onOpen} />
      ))}
    </div>
  );
}

function Toast({ n, onDismiss, onOpen }) {
  const timer = useRef(null);
  const kind = kindInfo(n.kind);
  const close = () => onDismiss(n.notification_id);

  const start = () => {
    clearTimeout(timer.current);
    timer.current = setTimeout(close, SHOW_MS);
  };
  const pause = () => clearTimeout(timer.current);

  useEffect(() => {
    start();
    return pause;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <div className="toast" role="status" onMouseEnter={pause} onMouseLeave={start} onFocus={pause} onBlur={start}>
      <span className={`notif-dot tone-${kind.tone}`} aria-hidden="true" />
      <div className="toast-main">
        <div className="notif-meta">
          <span className="eyebrow">{kind.label}</span>
          <span className="muted tabular">{fmtTime(n.created_at)}</span>
        </div>
        <div className="notif-title">{n.title}</div>
        <p className="toast-body">{popupText(n.message)}</p>
        <div className="btn-row">
          <button
            className="btn btn-secondary btn-sm"
            onClick={() => {
              onOpen(n);
              close();
            }}
          >
            View
          </button>
        </div>
      </div>
      <button className="toast-close" aria-label="Close" onClick={close}>
        ×
      </button>
    </div>
  );
}
