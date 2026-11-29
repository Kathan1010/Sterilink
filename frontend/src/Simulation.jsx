import { useCallback, useEffect, useState } from "react";
import {
  completeBatch,
  failAutoclave,
  fetchLatestReplan,
  fetchSimulationState,
  setAutoclaveStatus,
  startBatch,
} from "./api";
import StatusBadge from "./StatusBadge";
import { contentsLabel, fmtRange, fmtTime } from "./format";

const ACTIVE = ["PLANNED", "RUNNING"];
const POLL_MS = 10000;

export default function Simulation({ token, role, onChanged }) {
  const canOperate = role === "STERILISATION_STAFF" || role === "ADMIN";
  const [state, setState] = useState(null);
  const [report, setReport] = useState(null);
  const [selectedAc, setSelectedAc] = useState("");
  const [showHistory, setShowHistory] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);

  const reload = useCallback(async () => {
    const s = await fetchSimulationState(token);
    setState(s);
    return s;
  }, [token]);

  useEffect(() => {
    reload().catch((e) => setError(e.message));
    fetchLatestReplan(token).then(setReport).catch(() => {});
    const t = setInterval(() => reload().catch(() => {}), POLL_MS);
    return () => clearInterval(t);
  }, [reload, token]);

  async function act(fn, successText) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const result = await fn();
      if (result && result.summary) setReport(result);
      setNotice(typeof successText === "function" ? successText(result) : successText);
      await reload();
      onChanged?.();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  const autoclaves = state?.autoclaves ?? [];
  const batches = (state?.batches ?? []).filter((b) => showHistory || ACTIVE.includes(b.status));
  const selected = autoclaves.find((a) => String(a.autoclave_id) === String(selectedAc));
  const outOfService = selected && ["FAILED", "MAINTENANCE"].includes(selected.status);

  const doFail = (ac) =>
    act(() => failAutoclave(token, ac.autoclave_id), (r) => replanSummary(ac.autoclave_name, "failed", r));
  const doMaintenance = (ac) =>
    act(
      () => setAutoclaveStatus(token, ac.autoclave_id, "MAINTENANCE"),
      (r) => replanSummary(ac.autoclave_name, "taken into maintenance", r),
    );
  const doRestore = (ac) =>
    act(
      () => setAutoclaveStatus(token, ac.autoclave_id, "AVAILABLE"),
      (r) =>
        `${ac.autoclave_name} is available again.` +
        (r.batches.length ? ` Retried ${r.batches.length} unresolved batch(es).` : ""),
    );

  return (
    <div className="sim">
      {/* C. Simulation controls */}
      <section className="card controls">
        <div className="section-head">
          <h2>Simulation controls</h2>
          <span className="muted">
            Live data from the backend · refreshed {state ? fmtTime(state.now) : "-"}
            <button className="link-button" onClick={() => reload()}>
              Refresh
            </button>
          </span>
        </div>
        {!canOperate && (
          <div className="info">Read-only view. Sterilisation staff and admins can run simulation actions.</div>
        )}
        <div className="inline-form">
          <label>
            Autoclave
            <select value={selectedAc} onChange={(e) => setSelectedAc(e.target.value)}>
              <option value="">Select an autoclave</option>
              {autoclaves.map((a) => (
                <option key={a.autoclave_id} value={a.autoclave_id}>
                  {a.autoclave_name} · {a.process_name} · {a.status}
                </option>
              ))}
            </select>
          </label>
          <button
            className="danger"
            disabled={!canOperate || busy || !selected || selected.status === "FAILED"}
            onClick={() => doFail(selected)}
          >
            Trigger failure
          </button>
          <button
            className="secondary"
            disabled={!canOperate || busy || !selected || outOfService}
            onClick={() => doMaintenance(selected)}
          >
            Set maintenance
          </button>
          <button
            className="ok"
            disabled={!canOperate || busy || !selected || !outOfService}
            onClick={() => doRestore(selected)}
          >
            Restore availability
          </button>
        </div>
        <p className="hint">
          Start and complete individual sterilisation cycles from the batch table below. A failure interrupts the
          running cycle (its load is not sterile) and Sterilink books a complete new cycle elsewhere.
        </p>
        {error && <div className="error">{error}</div>}
        {notice && <div className="success">{notice}</div>}
      </section>

      {/* A. Autoclave overview */}
      <section className="card">
        <h2>Autoclaves</h2>
        <div className="ac-grid">
          {autoclaves.map((a) => (
            <div
              key={a.autoclave_id}
              className={`ac-card status-${a.status.toLowerCase()} ${
                String(a.autoclave_id) === String(selectedAc) ? "selected" : ""
              }`}
              onClick={() => setSelectedAc(String(a.autoclave_id))}
            >
              <div className="ac-head">
                <strong>{a.autoclave_name}</strong>
                <StatusBadge status={a.status} />
              </div>
              <div className="ac-meta">
                {a.process_name} · {Number(a.temperature_c)}°C · {a.duration_min} min
                <br />
                Capacity {a.capacity} items · {a.planned_count} planned
              </div>
              <div className="ac-cycle">
                {a.current_batch ? (
                  <>
                    <span className="label">Running</span> Batch #{a.current_batch.batch_id} (op #
                    {a.current_batch.operation_id}) until {fmtTime(a.current_batch.expected_end)}
                  </>
                ) : a.next_batch ? (
                  <>
                    <span className="label">Next</span> Batch #{a.next_batch.batch_id} (op #
                    {a.next_batch.operation_id}) {fmtRange(a.next_batch.start_time, a.next_batch.expected_end)}
                  </>
                ) : (
                  <span className="muted">No cycle scheduled</span>
                )}
              </div>
            </div>
          ))}
        </div>
      </section>

      {/* D. Replanning results */}
      <ReplanResults report={report} />

      {/* B. Batch overview */}
      <section className="card">
        <div className="section-head">
          <h2>Sterilisation batches</h2>
          <label className="checkbox">
            <input type="checkbox" checked={showHistory} onChange={(e) => setShowHistory(e.target.checked)} />
            Show completed / failed / affected
          </label>
        </div>
        <div className="table-wrap">
          <table className="batch-table">
            <thead>
              <tr>
                <th>Batch</th>
                <th>Operation</th>
                <th>Equipment</th>
                <th>Autoclave</th>
                <th>Start → expected end</th>
                <th>Status</th>
                {canOperate && <th />}
              </tr>
            </thead>
            <tbody>
              {batches.map((b) => (
                <tr key={b.batch_id} className={`row-${b.status.toLowerCase()}`}>
                  <td>
                    #{b.batch_id}
                    {b.replaces_batch_id && <div className="tiny">recovers #{b.replaces_batch_id}</div>}
                  </td>
                  <td>
                    #{b.operation_id} {b.procedure_name}
                    <div className="tiny">
                      starts {fmtTime(b.scheduled_start)} · <StatusBadge status={b.operation_status} />
                    </div>
                  </td>
                  <td className="equip">
                    {contentsLabel(b.contents)}
                    <div className="tiny">
                      load {b.load}/{b.capacity}
                    </div>
                  </td>
                  <td>{b.autoclave_name}</td>
                  <td>
                    {fmtRange(b.start_time, b.expected_end)}
                    {ACTIVE.includes(b.status) && (
                      <div className={`tiny ${b.on_time ? "ok-text" : "warn-text"}`}>
                        {b.on_time ? "meets" : "misses"} {fmtTime(b.deadline)} ready deadline
                      </div>
                    )}
                  </td>
                  <td>
                    <StatusBadge status={b.status} />
                    {b.replaced_by_batch_id && <div className="tiny">→ recovered by #{b.replaced_by_batch_id}</div>}
                    {b.status === "FAILED" && <div className="tiny warn-text">interrupted – not sterile</div>}
                  </td>
                  {canOperate && (
                    <td className="actions">
                      {b.status === "PLANNED" && (
                        <button
                          className="small"
                          disabled={busy}
                          onClick={() =>
                            act(() => startBatch(token, b.batch_id), `Cycle for batch #${b.batch_id} started.`)
                          }
                        >
                          Start cycle
                        </button>
                      )}
                      {b.status === "RUNNING" && (
                        <button
                          className="small ok"
                          disabled={busy}
                          onClick={() =>
                            act(
                              () => completeBatch(token, b.batch_id),
                              `Cycle for batch #${b.batch_id} completed; equipment is sterile.`,
                            )
                          }
                        >
                          Complete cycle
                        </button>
                      )}
                    </td>
                  )}
                </tr>
              ))}
              {batches.length === 0 && (
                <tr>
                  <td colSpan={7} className="empty">
                    No batches.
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

function replanSummary(name, verb, r) {
  const s = r.summary;
  if (!s.affected_batches) return `${name} ${verb}. No batches were affected.`;
  return (
    `${name} ${verb}. ${s.affected_batches} batch(es) affected: ${s.rerouted} rerouted, ` +
    `${s.no_alternative} without alternative. ${s.operations_at_risk} operation(s) at risk.`
  );
}

function ReplanResults({ report }) {
  if (!report) {
    return (
      <section className="card">
        <h2>Replanning results</h2>
        <p className="muted">No autoclave failure has been simulated yet.</p>
      </section>
    );
  }
  const s = report.summary;
  const onSchedule = report.operations.filter((o) => o.on_schedule);
  const atRisk = report.operations.filter((o) => !o.on_schedule);
  const eventLabel = { FAILURE: "failed", MAINTENANCE: "taken into maintenance", RESTORED: "restored" }[report.event];

  return (
    <section className="card replan">
      <div className="section-head">
        <h2>Replanning results</h2>
        <span className="muted">
          {report.autoclave.autoclave_name} {eventLabel} at {fmtTime(report.occurred_at)}
          {report.triggered_by ? ` by ${report.triggered_by}` : ""}
        </span>
      </div>

      <div className="tiles">
        <Tile label={report.event === "RESTORED" ? "Restored autoclave" : "Failed autoclave"} value={report.autoclave.autoclave_name} tone={report.event === "RESTORED" ? "neutral" : "bad"} />
        <Tile label="Affected batches" value={s.affected_batches} />
        <Tile label="Rerouted" value={s.rerouted} tone="good" />
        <Tile label="No feasible alternative" value={s.no_alternative} tone={s.no_alternative ? "bad" : "neutral"} />
        <Tile label="Operations on schedule" value={s.operations_on_schedule} tone="good" />
        <Tile label="Operations at risk" value={s.operations_at_risk} tone={s.operations_at_risk ? "warn" : "neutral"} />
      </div>

      {report.batches.length > 0 && (
        <div className="table-wrap">
          <table className="replan-table">
            <thead>
              <tr>
                <th>Affected batch</th>
                <th>Equipment</th>
                <th>Original assignment</th>
                <th>New assignment</th>
                <th>Outcome</th>
              </tr>
            </thead>
            <tbody>
              {report.batches.map((b) => (
                <tr key={b.batch_id} className={b.outcome === "REROUTED" ? "outcome-ok" : "outcome-bad"}>
                  <td>
                    #{b.batch_id} · op #{b.operation_id} {b.procedure_name}
                    <div className="tiny">
                      {b.interrupted ? "Interrupted while running – load not sterile" : "Was planned"}
                    </div>
                  </td>
                  <td className="equip">{contentsLabel(b.contents)}</td>
                  <td>
                    {b.original.autoclave_name}
                    <div className="tiny">{fmtRange(b.original.start_time, b.original.expected_end)}</div>
                  </td>
                  <td>
                    {b.new ? (
                      <>
                        {b.new.autoclave_name} · new cycle #{b.new.batch_id}
                        <div className="tiny">{fmtRange(b.new.start_time, b.new.expected_end)}</div>
                        <div className={`tiny ${b.on_time ? "ok-text" : "warn-text"}`}>
                          ready deadline {fmtTime(b.deadline)} · {b.on_time ? "on time" : "late"}
                        </div>
                      </>
                    ) : (
                      <span className="muted">—</span>
                    )}
                  </td>
                  <td>
                    {b.outcome === "REROUTED" ? (
                      <span className="pill pill-ok">Rerouted</span>
                    ) : (
                      <>
                        <span className="pill pill-bad">No feasible alternative</span>
                        <div className="tiny">{b.reason}</div>
                      </>
                    )}
                    <CandidateList candidates={b.candidates} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {report.operations.length > 0 && (
        <div className="op-columns">
          <div>
            <h3 className="ok-text">Remain on schedule ({onSchedule.length})</h3>
            {onSchedule.map((o) => (
              <OpLine key={o.operation_id} o={o} />
            ))}
            {onSchedule.length === 0 && <p className="muted">None</p>}
          </div>
          <div>
            <h3 className="warn-text">At risk of delay ({atRisk.length})</h3>
            {atRisk.map((o) => (
              <OpLine key={o.operation_id} o={o} />
            ))}
            {atRisk.length === 0 && <p className="muted">None – no delay alert sent to ENT.</p>}
            {atRisk.length > 0 && (
              <p className="tiny">Delay alert sent to ENT staff. Operations are not rescheduled automatically.</p>
            )}
          </div>
        </div>
      )}
    </section>
  );
}

function CandidateList({ candidates }) {
  if (!candidates?.length) return null;
  return (
    <details className="candidates">
      <summary>Autoclaves checked ({candidates.length})</summary>
      <ul>
        {candidates.map((c) => (
          <li key={c.autoclave_id}>
            <strong>{c.autoclave_name}</strong>: {c.result === "SELECTED" ? "selected" : c.reason}
            {(c.rejected_slots || []).map((r, i) => (
              <div key={i} className="tiny">
                {fmtTime(r.start_time)} rejected – {r.reason}
              </div>
            ))}
          </li>
        ))}
      </ul>
    </details>
  );
}

function OpLine({ o }) {
  return (
    <div className="op-line">
      <div>
        <strong>
          #{o.operation_id} {o.procedure_name}
        </strong>{" "}
        <StatusBadge status={o.new_status} />
      </div>
      <div className="tiny">
        Starts {fmtTime(o.scheduled_start)} · equipment ready by {fmtTime(o.ready_by)} · {o.reason}
      </div>
    </div>
  );
}

function Tile({ label, value, tone = "neutral" }) {
  return (
    <div className={`tile tone-${tone}`}>
      <div className="tile-value">{value}</div>
      <div className="tile-label">{label}</div>
    </div>
  );
}
