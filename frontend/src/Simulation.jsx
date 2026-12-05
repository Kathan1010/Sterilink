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
import { contentsLabel, fmtRange, fmtTime, humanize } from "./format";
import { PageHead } from "./ui";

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
        (r.batches.length ? ` Retried ${plural(r.batches.length, "unresolved batch", "unresolved batches")}.` : ""),
    );

  return (
    <div className="stack-lg enter">
      <PageHead
        title="Sterilisation"
        sub="Run cycles and simulate autoclave failures against live data. Sterilink reroutes affected batches automatically."
      >
        <div className="refresh">
          <span className="muted tabular">Updated {state ? fmtTime(state.now) : "–"}</span>
          <button className="btn btn-ghost btn-sm" onClick={() => reload().catch((e) => setError(e.message))}>
            Refresh
          </button>
        </div>
      </PageHead>

      <section className="panel">
        <div className="panel-head">
          <h2>Autoclaves</h2>
          {canOperate ? (
            <p className="muted">Select an autoclave to fail it, take it into maintenance or bring it back.</p>
          ) : (
            <p className="muted">Read-only. Sterilisation staff and admins can run simulation actions.</p>
          )}
        </div>

        <div className="ac-grid">
          {autoclaves.map((a) => {
            const isSelected = String(a.autoclave_id) === String(selectedAc);
            return (
              <button
                type="button"
                key={a.autoclave_id}
                className={`ac-card ac-${a.status.toLowerCase()} ${isSelected ? "selected" : ""}`}
                aria-pressed={isSelected}
                onClick={() => setSelectedAc(isSelected ? "" : String(a.autoclave_id))}
              >
                <div className="ac-head">
                  <strong>{a.autoclave_name}</strong>
                  <StatusBadge status={a.status} />
                </div>
                <div className="ac-meta tabular">
                  {a.process_name} · {Number(a.temperature_c)}°C · {a.duration_min} min
                </div>
                <div className="ac-stats tabular">
                  <span>
                    Capacity <b>{a.capacity}</b>
                  </span>
                  <span>
                    Planned <b>{a.planned_count}</b>
                  </span>
                </div>
                <div className="ac-cycle">
                  {a.current_batch ? (
                    <>
                      <span className="eyebrow">Running</span>
                      <span className="tabular">
                        Batch #{a.current_batch.batch_id} · op #{a.current_batch.operation_id} · until{" "}
                        {fmtTime(a.current_batch.expected_end)}
                      </span>
                    </>
                  ) : a.next_batch ? (
                    <>
                      <span className="eyebrow">Next</span>
                      <span className="tabular">
                        Batch #{a.next_batch.batch_id} · op #{a.next_batch.operation_id} ·{" "}
                        {fmtRange(a.next_batch.start_time, a.next_batch.expected_end)}
                      </span>
                    </>
                  ) : (
                    <span className="muted">No cycle scheduled</span>
                  )}
                </div>
              </button>
            );
          })}
          {autoclaves.length === 0 && <p className="empty">No autoclaves found.</p>}
        </div>

        {canOperate && (
          <div className={`ac-actions ${selected ? "open" : ""}`} aria-hidden={!selected}>
            <div className="ac-actions-inner">
              <span className="ac-actions-label">
                {selected ? (
                  <>
                    <b>{selected.autoclave_name}</b> is {humanize(selected.status).toLowerCase()}
                  </>
                ) : (
                  " "
                )}
              </span>
              <div className="btn-row">
                <button
                  className="btn btn-danger"
                  disabled={busy || !selected || selected.status === "FAILED"}
                  tabIndex={selected ? 0 : -1}
                  onClick={() => doFail(selected)}
                >
                  Trigger failure
                </button>
                <button
                  className="btn btn-secondary"
                  disabled={busy || !selected || outOfService}
                  tabIndex={selected ? 0 : -1}
                  onClick={() => doMaintenance(selected)}
                >
                  Set maintenance
                </button>
                <button
                  className="btn btn-secondary"
                  disabled={busy || !selected || !outOfService}
                  tabIndex={selected ? 0 : -1}
                  onClick={() => doRestore(selected)}
                >
                  Restore
                </button>
              </div>
            </div>
          </div>
        )}

        {error && (
          <div className="notice notice-bad" role="alert">
            {error}
          </div>
        )}
        {notice && (
          <div className="notice notice-good" role="status">
            {notice}
          </div>
        )}
      </section>

      <ReplanResults report={report} />

      <section className="panel flush">
        <div className="panel-head padded">
          <div>
            <h2>Batches</h2>
            <p className="muted">
              A failure interrupts the running cycle, so its load isn't sterile and a full new cycle is booked elsewhere.
            </p>
          </div>
          <label className="switch">
            <input type="checkbox" checked={showHistory} onChange={(e) => setShowHistory(e.target.checked)} />
            <span className="switch-track" aria-hidden="true" />
            Show finished
          </label>
        </div>
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th className="num">Batch</th>
                <th>Operation</th>
                <th>Equipment</th>
                <th>Autoclave</th>
                <th>Cycle</th>
                <th>Status</th>
                {canOperate && <th />}
              </tr>
            </thead>
            <tbody>
              {batches.map((b) => (
                <tr key={b.batch_id} className={`row-${b.status.toLowerCase()}`}>
                  <td className="num mono">
                    {b.batch_id}
                    {b.replaces_batch_id && <div className="sub">recovers #{b.replaces_batch_id}</div>}
                  </td>
                  <td>
                    <span className="strong">
                      #{b.operation_id} {b.procedure_name}
                    </span>
                    <div className="sub tabular">
                      Starts {fmtTime(b.scheduled_start)} · <StatusBadge status={b.operation_status} />
                    </div>
                  </td>
                  <td className="equip">
                    {contentsLabel(b.contents)}
                    <div className="sub tabular">
                      Load {b.load}/{b.capacity}
                    </div>
                  </td>
                  <td>{b.autoclave_name}</td>
                  <td className="tabular nowrap">
                    {fmtRange(b.start_time, b.expected_end)}
                    {ACTIVE.includes(b.status) && (
                      <div className={`sub ${b.on_time ? "text-good" : "text-warn"}`}>
                        {b.on_time ? "Ready by" : "Misses"} {fmtTime(b.deadline)} deadline
                      </div>
                    )}
                  </td>
                  <td>
                    <StatusBadge status={b.status} />
                    {b.replaced_by_batch_id && <div className="sub">Recovered by #{b.replaced_by_batch_id}</div>}
                    {b.status === "FAILED" && <div className="sub text-bad">Interrupted, not sterile</div>}
                  </td>
                  {canOperate && (
                    <td className="actions">
                      {b.status === "PLANNED" && (
                        <button
                          className="btn btn-secondary btn-sm"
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
                          className="btn btn-primary btn-sm"
                          disabled={busy}
                          onClick={() =>
                            act(
                              () => completeBatch(token, b.batch_id),
                              `Cycle for batch #${b.batch_id} completed. The equipment is sterile.`,
                            )
                          }
                        >
                          Complete
                        </button>
                      )}
                    </td>
                  )}
                </tr>
              ))}
              {batches.length === 0 && (
                <tr>
                  <td colSpan={7} className="empty">
                    {showHistory ? "No batches yet." : "No planned or running batches."}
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

function plural(n, one, many) {
  return `${n} ${n === 1 ? one : many}`;
}

function replanSummary(name, verb, r) {
  const s = r.summary;
  if (!s.affected_batches) return `${name} ${verb}. No batches were affected.`;
  return (
    `${name} ${verb}. ${plural(s.affected_batches, "batch", "batches")} affected: ${s.rerouted} rerouted, ` +
    `${s.no_alternative} without an alternative. ${plural(s.operations_at_risk, "operation", "operations")} at risk.`
  );
}

function ReplanResults({ report }) {
  if (!report) {
    return (
      <section className="panel">
        <div className="panel-head">
          <h2>Replanning</h2>
        </div>
        <p className="empty-inline">Nothing to show yet. Fail an autoclave or take one into maintenance to see how Sterilink reroutes its work.</p>
      </section>
    );
  }
  const s = report.summary;
  const onSchedule = report.operations.filter((o) => o.on_schedule);
  const atRisk = report.operations.filter((o) => !o.on_schedule);
  const eventLabel = { FAILURE: "failed", MAINTENANCE: "went into maintenance", RESTORED: "was restored" }[report.event];

  return (
    <section className="panel flush">
      <div className="panel-head padded">
        <div>
          <h2>Replanning</h2>
          <p className="muted tabular">
            <b className="text-strong">{report.autoclave.autoclave_name}</b> {eventLabel} at {fmtTime(report.occurred_at)}
            {report.triggered_by ? `, by ${report.triggered_by}` : ""}
          </p>
        </div>
      </div>

      <div className="stats">
        <Stat label="Affected batches" value={s.affected_batches} />
        <Stat label="Rerouted" value={s.rerouted} tone={s.rerouted ? "good" : undefined} />
        <Stat label="No alternative" value={s.no_alternative} tone={s.no_alternative ? "bad" : undefined} />
        <Stat label="Still on schedule" value={s.operations_on_schedule} tone={s.operations_on_schedule ? "good" : undefined} />
        <Stat label="At risk" value={s.operations_at_risk} tone={s.operations_at_risk ? "warn" : undefined} />
      </div>

      {report.batches.length > 0 && (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th>Affected batch</th>
                <th>Equipment</th>
                <th>Was</th>
                <th>Now</th>
                <th>Outcome</th>
              </tr>
            </thead>
            <tbody>
              {report.batches.map((b) => (
                <tr key={b.batch_id}>
                  <td>
                    <span className="strong tabular">
                      #{b.batch_id} · op #{b.operation_id} {b.procedure_name}
                    </span>
                    <div className="sub">{b.interrupted ? "Interrupted mid-cycle, load not sterile" : "Was planned"}</div>
                  </td>
                  <td className="equip">{contentsLabel(b.contents)}</td>
                  <td className="nowrap">
                    {b.original.autoclave_name}
                    <div className="sub tabular">{fmtRange(b.original.start_time, b.original.expected_end)}</div>
                  </td>
                  <td className="nowrap">
                    {b.new ? (
                      <>
                        {b.new.autoclave_name} <span className="muted tabular">· #{b.new.batch_id}</span>
                        <div className="sub tabular">{fmtRange(b.new.start_time, b.new.expected_end)}</div>
                        <div className={`sub tabular ${b.on_time ? "text-good" : "text-warn"}`}>
                          {b.on_time ? "On time" : "Late"} for {fmtTime(b.deadline)} deadline
                        </div>
                      </>
                    ) : (
                      <span className="muted">–</span>
                    )}
                  </td>
                  <td>
                    {b.outcome === "REROUTED" ? (
                      <span className="status tone-good">Rerouted</span>
                    ) : (
                      <>
                        <span className="status tone-bad">No alternative</span>
                        <div className="sub">{b.reason}</div>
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
            <h3>
              On schedule <span className="muted tabular">{onSchedule.length}</span>
            </h3>
            {onSchedule.map((o) => (
              <OpLine key={o.operation_id} o={o} />
            ))}
            {onSchedule.length === 0 && <p className="muted">None</p>}
          </div>
          <div>
            <h3>
              At risk of delay <span className="muted tabular">{atRisk.length}</span>
            </h3>
            {atRisk.map((o) => (
              <OpLine key={o.operation_id} o={o} />
            ))}
            {atRisk.length === 0 && <p className="muted">None, so no delay alert went to ENT.</p>}
            {atRisk.length > 0 && (
              <p className="sub">ENT staff got a delay alert. Operations aren't rescheduled automatically.</p>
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
      <summary>
        {candidates.length} {candidates.length === 1 ? "autoclave" : "autoclaves"} checked
      </summary>
      <ul>
        {candidates.map((c) => (
          <li key={c.autoclave_id}>
            <b>{c.autoclave_name}</b>: {c.result === "SELECTED" ? "selected" : c.reason}
            {(c.rejected_slots || []).map((r, i) => (
              <div key={i} className="sub tabular">
                {fmtTime(r.start_time)} rejected: {r.reason}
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
      <div className="op-line-head">
        <span className="strong tabular">
          #{o.operation_id} {o.procedure_name}
        </span>
        <StatusBadge status={o.new_status} />
      </div>
      <div className="sub tabular">
        Starts {fmtTime(o.scheduled_start)} · ready by {fmtTime(o.ready_by)} · {o.reason}
      </div>
    </div>
  );
}

function Stat({ label, value, tone }) {
  return (
    <div className={`stat ${tone ? `stat-${tone}` : ""}`}>
      <div className="stat-value tabular">{value}</div>
      <div className="stat-label">{label}</div>
    </div>
  );
}
