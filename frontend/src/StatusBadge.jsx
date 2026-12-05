import { STATUS_TONES, humanize } from "./format";

export default function StatusBadge({ status }) {
  if (!status) return null;
  const tone = STATUS_TONES[status] || "neutral";
  return <span className={`status tone-${tone}`}>{humanize(status)}</span>;
}
