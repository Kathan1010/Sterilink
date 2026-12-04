import { useState } from "react";
import { askAssistant } from "./api";

const EXAMPLES = [
  "Which operations are at risk of delay?",
  "How much linen equipment is available?",
  "Show the autoclave schedule",
  "Are all operations on time?",
  "Which equipment is fully committed?",
];

function cell(v) {
  if (v === null || v === undefined) return "—";
  if (typeof v === "boolean") return v ? "yes" : "no";
  // Render ISO timestamps a bit more readably.
  if (typeof v === "string" && /^\d{4}-\d{2}-\d{2}T/.test(v)) {
    return new Date(v).toLocaleString();
  }
  return String(v);
}

export default function Assistant({ token }) {
  const [question, setQuestion] = useState("");
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);

  async function run(q) {
    const text = (q ?? question).trim();
    if (!text) return;
    setQuestion(text);
    setLoading(true);
    setError(null);
    setResult(null);
    try {
      setResult(await askAssistant(token, text));
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  }

  return (
    <section className="card">
      <h2>Ask the data</h2>
      <p className="muted">
        Ask a question in plain English. It is turned into a read-only SQL query
        over the reporting views and run through the restricted database role —
        the assistant can read, never change, the data.
      </p>

      <form
        className="inline-form"
        onSubmit={(e) => { e.preventDefault(); run(); }}
      >
        <label style={{ flex: 1, minWidth: 320 }}>
          Question
          <input
            type="text"
            value={question}
            placeholder="e.g. which operations are at risk?"
            onChange={(e) => setQuestion(e.target.value)}
          />
        </label>
        <button type="submit" disabled={loading}>
          {loading ? "Thinking…" : "Ask"}
        </button>
      </form>

      <div style={{ marginTop: 10 }}>
        {EXAMPLES.map((ex) => (
          <button key={ex} className="small secondary" style={{ margin: "0 6px 6px 0" }}
                  onClick={() => run(ex)} disabled={loading}>
            {ex}
          </button>
        ))}
      </div>

      {error && <div className="error" style={{ marginTop: 14 }}>{error}</div>}

      {result && (
        <div style={{ marginTop: 16 }}>
          <div className="tiny muted">
            Generated SQL · provider: {result.provider} · {result.row_count} row(s)
          </div>
          <pre className="notif-body" style={{ background: "#f4f5f7", padding: "10px 12px", borderRadius: 6 }}>
            {result.sql}
          </pre>

          {result.rows.length === 0 ? (
            <p className="empty">No rows matched.</p>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>{result.columns.map((c) => <th key={c}>{c.replace(/_/g, " ")}</th>)}</tr>
                </thead>
                <tbody>
                  {result.rows.map((row, i) => (
                    <tr key={i}>
                      {result.columns.map((c) => <td key={c}>{cell(row[c])}</td>)}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
