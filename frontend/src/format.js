import { clockNow } from "./clock";

// Every status value the database allows (see database/schema.sql), mapped to
// a tone. Colours live in index.css so the palette stays in one place.
export const STATUS_TONES = {
  // operations
  SCHEDULED: "neutral",
  PLANNED: "info",
  READY: "good",
  AT_RISK: "warn",
  DELAYED: "warn",
  IN_PROGRESS: "active",
  COMPLETED: "good",
  CANCELLED: "neutral",
  // batches (scheduling view)
  RUNNING: "active",
  FAILED: "bad",
  AFFECTED: "warn",
  REROUTED: "info",
  // autoclaves (machine status)
  AVAILABLE: "good",
  MAINTENANCE: "neutral",
};

// Labels that differ from the raw value. AT_RISK (sterile equipment won't be
// ready by the deadline) is shown as Delayed; an available machine is Idle.
const STATUS_LABELS = {
  AT_RISK: "Delayed",
  SCHEDULED: "Unplanned",
  AVAILABLE: "Idle",
  IN_PROGRESS: "In progress",
};

export function statusLabel(value) {
  return STATUS_LABELS[value] || humanize(value);
}

// Operation statuses a user can filter by (label -> raw values).
export const OPERATION_FILTERS = [
  ["PLANNED", "Planned", ["PLANNED", "SCHEDULED"]],
  ["READY", "Ready", ["READY"]],
  ["DELAYED", "Delayed", ["AT_RISK", "DELAYED"]],
  ["IN_PROGRESS", "In progress", ["IN_PROGRESS"]],
  ["COMPLETED", "Completed", ["COMPLETED"]],
  ["CANCELLED", "Cancelled", ["CANCELLED"]],
];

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
  const sameDay = d.toDateString() === new Date(clockNow()).toDateString();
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

// "2026-12-06T14:30" (a datetime-local value) -> ISO string, or "" if empty.
export function localToIso(value) {
  return value ? new Date(value).toISOString() : "";
}

// ISO string -> value for <input type="datetime-local">.
export function isoToLocal(value) {
  if (!value) return "";
  const d = new Date(value);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

export function plural(n, one, many) {
  return `${n} ${n === 1 ? one : many}`;
}

// Value for <input type="datetime-local" min>: the backend rejects starts in the past.
export function localInputNow() {
  const d = new Date(clockNow());
  d.setSeconds(0, 0);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}
