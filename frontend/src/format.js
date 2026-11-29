export const STATUS_COLORS = {
  // operations
  SCHEDULED: "#9aa0a6",
  PLANNED: "#1a73e8",
  READY: "#188038",
  AT_RISK: "#e37400",
  DELAYED: "#d93025",
  COMPLETED: "#188038",
  CANCELLED: "#9aa0a6",
  // batches
  RUNNING: "#7b1fa2",
  FAILED: "#d93025",
  AFFECTED: "#b06000",
  // autoclaves
  AVAILABLE: "#188038",
  MAINTENANCE: "#5f6368",
};

export function fmtTime(value) {
  if (!value) return "-";
  const d = new Date(value);
  const sameDay = d.toDateString() === new Date().toDateString();
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return sameDay ? time : `${d.toLocaleDateString([], { day: "2-digit", month: "short" })} ${time}`;
}

export function fmtRange(start, end) {
  return `${fmtTime(start)} – ${fmtTime(end)}`;
}

export function contentsLabel(contents) {
  return (contents || []).map((c) => `${c.quantity}× ${c.equipment_name}`).join(", ");
}
