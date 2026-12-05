// Every status value the database allows (see database/schema.sql), mapped to
// a tone. Colours live in index.css so the palette stays in one place.
export const STATUS_TONES = {
  // operations
  SCHEDULED: "neutral",
  PLANNED: "info",
  READY: "good",
  AT_RISK: "warn",
  DELAYED: "bad",
  COMPLETED: "good",
  CANCELLED: "neutral",
  // batches
  RUNNING: "active",
  FAILED: "bad",
  AFFECTED: "warn",
  // autoclaves
  AVAILABLE: "good",
  MAINTENANCE: "neutral",
};

export const ROLE_LABELS = {
  ENT_SCHEDULER: "ENT scheduler",
  STERILISATION_STAFF: "Sterilisation staff",
  ADMIN: "Admin",
};

export function humanize(value) {
  if (!value) return "";
  const text = value.replaceAll("_", " ").toLowerCase();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function fmtTime(value) {
  if (!value) return "–";
  const d = new Date(value);
  const sameDay = d.toDateString() === new Date().toDateString();
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return sameDay ? time : `${d.toLocaleDateString([], { day: "2-digit", month: "short" })} ${time}`;
}

export function fmtDateTime(value) {
  if (!value) return "–";
  return new Date(value).toLocaleString([], {
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function fmtRange(start, end) {
  return `${fmtTime(start)} – ${fmtTime(end)}`;
}

export function contentsLabel(contents) {
  return (contents || []).map((c) => `${c.quantity}× ${c.equipment_name}`).join(", ");
}

// Value for <input type="datetime-local" min>: the backend rejects starts in the past.
export function localInputNow() {
  const d = new Date();
  d.setSeconds(0, 0);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}
