import { useCallback, useEffect, useMemo, useState } from "react";
import { fetchAutoclaves, fetchOperations } from "./api";
import StatusBadge from "./StatusBadge";
import { OperationsTable } from "./Operations";
import { OPERATION_FILTERS, contentsLabel, fmtRange, fmtTime, localToIso, plural } from "./format";
import { PageHead } from "./ui";
import { CycleProgress } from "./SimClock";
import { usePollMs } from "./clock";

const POLL_MS = 15000;

// Admin: every operation, with search and filters by date and status.
export function AdminOperations({ token }) {
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [operations, setOperations] = useState([]);
  const [selectedId, setSelectedId] = useState(null);
  const [error, setError] = useState(null);

  const filters = useMemo(
    () => ({
      q: q.trim(),
      status: OPERATION_FILTERS.find(([k]) => k === status)?.[2],
      dateFrom: dateFrom ? localToIso(`${dateFrom}T00:00`) : "",
      // Inclusive "to" date: everything before the start of the next day.
      dateTo: dateTo ? localToIso(`${nextDay(dateTo)}T00:00`) : "",
    }),
    [q, status, dateFrom, dateTo],
  );

  const pollMs = usePollMs(POLL_MS);
  const load = useCallback(() => {
    fetchOperations(token, filters)
      .then((rows) => {
        setOperations(rows);
        setError(null);
      })
      .catch((e) => setError(e.message));
  }, [token, filters]);

  useEffect(() => {
    const t0 = setTimeout(load, 200); // debounce typing in the search box
    const t = setInterval(load, pollMs);
    return () => {
      clearTimeout(t0);
      clearInterval(t);
    };
  }, [load, pollMs]);

  const counts = OPERATION_FILTERS.map(([k, label, values]) => [k, label, operations.filter((o) => values.includes(o.status)).length]);

  return (
    <div className="stack-lg enter">
      <PageHead title="Operations" sub="Every scheduled operation, its sterilisation progress and status." />

      <section className="panel">
        <div className="filter-row">
          <label className="field">
            <span>Search</span>
            <input type="search" value={q} placeholder="Procedure, scheduler or #id" onChange={(e) => setQ(e.target.value)} />
          </label>
          <label className="field">
            <span>Status</span>
            <select value={status} onChange={(e) => setStatus(e.target.value)}>
              <option value="">All statuses</option>
              {OPERATION_FILTERS.map(([k, label]) => (
                <option key={k} value={k}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>From</span>
            <input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} />
          </label>
          <label className="field">
            <span>To</span>
            <input type="date" value={dateTo} min={dateFrom || undefined} onChange={(e) => setDateTo(e.target.value)} />
          </label>
          <button
            className="btn btn-ghost"
            disabled={!q && !status && !dateFrom && !dateTo}
            onClick={() => {
              setQ("");
              setStatus("");
              setDateFrom("");
              setDateTo("");
            }}
          >
            Clear
          </button>
        </div>
        {!status && (
          <p className="sub tabular">
            {counts.filter(([, , n]) => n).map(([, label, n]) => `${label} ${n}`).join(" · ") || "No operations match."}
          </p>
        )}
      </section>

      {error && (
        <div className="notice notice-bad" role="alert">
          {error}
        </div>
      )}

      <OperationsTable
        token={token}
        operations={operations}
        selectedId={selectedId}
        onSelect={setSelectedId}
        title="All operations"
        emptyText="No operations match these filters."
        extraColumns
      />
    </div>
  );
}

function nextDay(date) {
  const d = new Date(`${date}T00:00`);
  d.setDate(d.getDate() + 1);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

const MACHINE_STATUSES = [
  ["AVAILABLE", "Idle"],
  ["RUNNING", "Running"],
  ["FAILED", "Failed"],
  ["MAINTENANCE", "Maintenance"],
];

// Admin: every autoclave, its machine status, current cycle and assigned
// batches. Machine status and batch (scheduling) status are separate columns.
export function AdminAutoclaves({ token }) {
  const [state, setState] = useState(null);
  const [q, setQ] = useState("");
  const [machine, setMachine] = useState("");
  const [process, setProcess] = useState("");
  const [showInactive, setShowInactive] = useState(false);
  const [error, setError] = useState(null);

  const pollMs = usePollMs(POLL_MS);
  const load = useCallback(() => {
    fetchAutoclaves(token, true)
      .then((s) => {
        setState(s);
        setError(null);
      })
      .catch((e) => setError(e.message));
  }, [token]);

  useEffect(() => {
    load();
    const t = setInterval(load, pollMs);
    return () => clearInterval(t);
  }, [load, pollMs]);

  const all = state?.autoclaves ?? [];
  const processes = [...new Set(all.map((a) => a.process_name))];
  const needle = q.trim().toLowerCase();
  const rows = all.filter(
    (a) =>
      (showInactive || a.is_active) &&
      (!machine || a.status === machine) &&
      (!process || a.process_name === process) &&
      (!needle ||
        a.autoclave_name.toLowerCase().includes(needle) ||
        a.process_name.toLowerCase().includes(needle) ||
        [a.current_batch, ...a.upcoming_batches]
          .filter(Boolean)
          .some((b) => `#${b.batch_id} #${b.operation_id} ${b.procedure_name}`.toLowerCase().includes(needle))),
  );

  return (
    <div className="stack-lg enter">
      <PageHead title="Autoclaves" sub="Machine status, current cycles and assigned batches. Read-only: sterilisation staff run the machines.">
        <div className="refresh">
          <span className="muted tabular">Updated {state ? fmtTime(state.now) : "–"}</span>
          <button className="btn btn-ghost btn-sm" onClick={load}>
            Refresh
          </button>
        </div>
      </PageHead>

      <section className="panel">
        <div className="filter-row">
          <label className="field">
            <span>Search</span>
            <input type="search" value={q} placeholder="Autoclave, process, batch or operation" onChange={(e) => setQ(e.target.value)} />
          </label>
          <label className="field">
            <span>Machine status</span>
            <select value={machine} onChange={(e) => setMachine(e.target.value)}>
              <option value="">All</option>
              {MACHINE_STATUSES.map(([k, label]) => (
                <option key={k} value={k}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>Process</span>
            <select value={process} onChange={(e) => setProcess(e.target.value)}>
              <option value="">All</option>
              {processes.map((p) => (
                <option key={p} value={p}>
                  {p}
                </option>
              ))}
            </select>
          </label>
          <label className="switch">
            <input type="checkbox" checked={showInactive} onChange={(e) => setShowInactive(e.target.checked)} />
            <span className="switch-track" aria-hidden="true" />
            Show deactivated
          </label>
        </div>
        <p className="sub">
          Machine status: Idle, Running, Failed, Maintenance. Batch status: Planned, Delayed (misses its ready deadline or
          has no machine yet), Running, Failed (interrupted, not sterile), Rerouted, Completed.
        </p>
      </section>

      {error && (
        <div className="notice notice-bad" role="alert">
          {error}
        </div>
      )}

      <section className="panel flush">
        <div className="panel-head padded">
          <h2>Autoclaves</h2>
          <span className="muted tabular">{plural(rows.length, "autoclave", "autoclaves")}</span>
        </div>
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th>Autoclave</th>
                <th>Machine status</th>
                <th>Current cycle</th>
                <th>Assigned batches</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((a) => (
                <tr key={a.autoclave_id}>
                  <td>
                    <span className="strong">{a.autoclave_name}</span>
                    <div className="sub tabular">
                      {a.process_name} · {Number(a.temperature_c)}°C · {a.duration_min} min · capacity {a.capacity}
                    </div>
                    {!a.is_active && <div className="sub text-bad">Deactivated</div>}
                  </td>
                  <td>
                    <StatusBadge status={a.status} />
                  </td>
                  <td className="tabular">
                    {a.current_batch ? (
                      <>
                        Batch #{a.current_batch.batch_id} · op #{a.current_batch.operation_id}
                        <div className="sub">
                          Started {fmtTime(a.current_batch.actual_start)}
                          {a.current_batch.started_by_name ? ` by ${a.current_batch.started_by_name}` : ""} · ends{" "}
                          {fmtTime(a.current_batch.expected_end)}
                        </div>
                        <CycleProgress start={a.current_batch.actual_start || a.current_batch.start_time} end={a.current_batch.expected_end} />
                      </>
                    ) : (
                      <span className="muted">None</span>
                    )}
                  </td>
                  <td>
                    {a.upcoming_batches.length === 0 && <span className="muted">None</span>}
                    {a.upcoming_batches.map((b) => (
                      <div key={b.batch_id} className="op-line">
                        <div className="op-line-head">
                          <span className="tabular">
                            #{b.batch_id} · op #{b.operation_id} {b.procedure_name}
                          </span>
                          <StatusBadge status={b.display_status} />
                        </div>
                        <div className="sub tabular">
                          {fmtRange(b.start_time, b.expected_end)} · {contentsLabel(b.contents)}
                          {b.approved_at ? "" : " · not approved yet"}
                        </div>
                      </div>
                    ))}
                  </td>
                </tr>
              ))}
              {rows.length === 0 && (
                <tr>
                  <td colSpan={4} className="empty">
                    No autoclaves match these filters.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
