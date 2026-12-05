import { useState } from "react";
import { askAssistant } from "./api";
import { fmtDateTime, humanize } from "./format";
import { PageHead } from "./ui";

const EXAMPLES = [
  "Which operations are at risk of delay?",
  "How much linen equipment is available?",
  "Show the autoclave schedule",
  "Are all operations on time?",
  "Which equipment is fully committed?",
];

function cell(v) {
  if (v === null || v === undefined) return "–";
  if (typeof v === "boolean") return v ? "Yes" : "No";
  // Render ISO timestamps the same way as the rest of the app.
  if (typeof v === "string" && /^\d{4}-\d{2}-\d{2}T/.test(v)) return fmtDateTime(v);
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
    <div className="stack-lg enter">
      <PageHead
        title="Ask the data"
        sub="Ask in plain English. Sterilink turns it into a read-only SQL query over the reporting views and runs it through a restricted database role, so it can read the data but never change it."
      />

      <section className="panel">
        <div className="panel-head">
          <h2>Ask a question</h2>
        </div>
        <form
          className="form-row ask-row"
          onSubmit={(e) => { e.preventDefault(); run(); }}
        >
          <label className="field">
            <span>Question</span>
            <input
              type="text"
              value={question}
              placeholder="e.g. Which operations are at risk?"
              onChange={(e) => setQuestion(e.target.value)}
            />
          </label>
          <button type="submit" className="btn btn-primary" disabled={loading}>
            {loading ? "Thinking…" : "Ask"}
          </button>
        </form>

        <div className="stack">
          <span className="eyebrow">Try one of these</span>
          <div className="btn-row">
            {EXAMPLES.map((ex) => (
              <button
                key={ex}
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => run(ex)}
                disabled={loading}
              >
                {ex}
              </button>
            ))}
          </div>
        </div>
      </section>

      {error && (
        <div className="notice notice-bad" role="alert">
          {error}
        </div>
      )}

      {result && (
        <section className="panel flush">
          <div className="panel-head padded">
            <h2>Answer</h2>
            <span className="muted tabular">
              {result.row_count} {result.row_count === 1 ? "row" : "rows"} · {result.provider}
            </span>
          </div>

          <div className="sql-block">
            <span className="eyebrow">Generated SQL</span>
            <pre className="mono">{result.sql}</pre>
          </div>

          {result.rows.length === 0 ? (
            <p className="empty">No rows matched.</p>
          ) : (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>{result.columns.map((c) => <th key={c}>{humanize(c)}</th>)}</tr>
                </thead>
                <tbody>
                  {result.rows.map((row, i) => (
                    <tr key={i}>
                      {result.columns.map((c) => (
                        <td key={c} className="tabular">{cell(row[c])}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
