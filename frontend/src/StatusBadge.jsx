import { STATUS_COLORS } from "./format";

export default function StatusBadge({ status }) {
  const color = STATUS_COLORS[status] || "#9aa0a6";
  return (
    <span className="badge" style={{ backgroundColor: color }}>
      {status.replace("_", " ")}
    </span>
  );
}
