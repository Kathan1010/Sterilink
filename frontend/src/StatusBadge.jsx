import { STATUS_TONES, statusLabel } from "./format";

export default function StatusBadge({ status, label }) {
  if (!status) return null;
  const tone = STATUS_TONES[status] || "neutral";
  return <span className={`status tone-${tone}`}>{label || statusLabel(status)}</span>;
}
