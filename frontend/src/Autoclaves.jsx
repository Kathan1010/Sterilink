import { useCallback, useEffect, useRef, useState } from "react";
import {
  approvePlan,
  completeBatch,
  fetchAutoclaves,
  fetchLatestReplan,
  reportFailure,
  restoreMachine,
  startBatch,
  startMaintenance,
} from "./api";
import StatusBadge from "./StatusBadge";
import { ReplanResults } from "./Replan";
import { contentsLabel, fmtRange, fmtTime, plural } from "./format";
import { PageHead } from "./ui";

const POLL_MS = 10000;

function useNow(ms = 15000) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(t);
  }, [ms]);
  return now;
}

function minutesBetween(a, b) {
  return Math.max(0, Math.ceil((b - a) / 60000));
}

// Sterilisation staff: machine status, cycles per autoclave, and the physical
// confirmations (loaded and started, completed and checked, machine failed,
// machine restored).
export default function Autoclaves({ token, onChanged }) {
  const [state, setState] = useState(null);
  const [report, setReport] = useState(null);
  const [selectedId, setSelectedId] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const [approved, setApproved] = useState([]);
  const now = useNow();

  const reload = useCallback(async () => {
    const s = await fetchAutoclaves(token);
    setState(s);
    return s;
  }, [token]);

  useEffect(() => {
    reload().catch((e) => setError(e.message));
    fetchLatestReplan(token).then(setReport).catch(() => {});
    const t = setInterval(() => reload().catch(() => {}), POLL_MS);
    return () => clearInterval(t);
  }, [reload, token]);

  async function act(fn, successText, { confirm } = {}) {
    if (confirm && !window.confirm(confirm)) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const result = await fn();
      if (result && result.summary) {
        setReport(result);
        setApproved([]);
      }
      setNotice(typeof successText === "function" ? successText(result) : successText);
      await reload();
      onChanged?.();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function approve(operationId) {
    setBusy(true);
    setError(null);
    try {
      const r = await approvePlan(token, operationId);
      setApproved((a) => [...a, operationId]);
      setNotice(`Revised plan for operation #${operationId} approved (${plural(r.approved_batch_ids.length, "batch", "batches")}).`);
      await reload();
      onChanged?.();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  const autoclaves = state?.autoclaves ?? [];
  const selected = autoclaves.find((a) => a.autoclave_id === selectedId);

  const doFail = (ac) =>
    act(() => reportFailure(token, ac.autoclave_id), (r) => replanSummary(ac.autoclave_name, "reported failed", r), {
      confirm: `Report ${ac.autoclave_name} as failed? A running cycle on it will be marked failed (its load is not sterile) and its batches will be replanned.`,
    });
  const doMaintenance = (ac) =>
    act(() => startMaintenance(token, ac.autoclave_id), (r) => replanSummary(ac.autoclave_name, "taken into maintenance", r), {
      confirm: `Take ${ac.autoclave_name} into maintenance? Its batches will be replanned on other machines.`,
    });
  const doRestore = (ac) =>
    act(
      () => restoreMachine(token, ac.autoclave_id),
      (r) =>
        `${ac.autoclave_name} is back in service.` +
        (r.batches.length ? ` Retried ${plural(r.batches.length, "unresolved batch", "unresolved batches")}.` : ""),
      { confirm: `Confirm ${ac.autoclave_name} has been repaired or maintained and is safe to use again?` },
    );

  return (
    <div className="stack-lg enter">
      <PageHead
        title="Autoclave"
        sub="Start a cycle only after loading the equipment, and mark it completed after checking it. Sterilink records your confirmations; it does not operate the machines."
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
          <p className="muted">Select an autoclave to see its current and upcoming cycles.</p>
        </div>

        <div className="ac-grid">
          {autoclaves.map((a) => {
            const isSelected = a.autoclave_id === selectedId;
            const out = ["FAILED", "MAINTENANCE"].includes(a.status);
            const toggle = () => setSelectedId(isSelected ? null : a.autoclave_id);
            return (
              <div
                key={a.autoclave_id}
                role="button"
                tabIndex={0}
                className={`ac-card ac-${a.status.toLowerCase()} ${isSelected ? "selected" : ""}`}
                aria-pressed={isSelected}
                onClick={toggle}
                onKeyDown={(e) => {
                  if (e.target === e.currentTarget && (e.key === "Enter" || e.key === " ")) {
                    e.preventDefault();
                    toggle();
                  }
                }}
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
                    Upcoming <b>{a.planned_count}</b>
                  </span>
                  {a.pending_approval > 0 && (
                    <span className="text-warn">
                      Unapproved <b>{a.pending_approval}</b>
                    </span>
                  )}
                </div>
                <div className="ac-cycle">
                  {a.current_batch ? (
                    <>
                      <span className="eyebrow">Running</span>
                      <span className="tabular">
                        Batch #{a.current_batch.batch_id} · op #{a.current_batch.operation_id} · until{" "}
                        {fmtTime(a.current_batch.expected_end)}
                      </span>
                      {new Date(a.current_batch.expected_end).getTime() <= now && (
                        <span className="text-warn">Cycle time elapsed: check the batch</span>
                      )}
                    </>
                  ) : a.upcoming_batches[0] ? (
                    <>
                      <span className="eyebrow">Next</span>
                      <span className="tabular">
                        Batch #{a.upcoming_batches[0].batch_id} · op #{a.upcoming_batches[0].operation_id} ·{" "}
                        {fmtRange(a.upcoming_batches[0].start_time, a.upcoming_batches[0].expected_end)}
                      </span>
                    </>
                  ) : (
                    <span className="muted">No cycle scheduled</span>
                  )}
                </div>
                <div className="btn-row" onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
                  {a.status !== "FAILED" && (
                    <button className="btn btn-danger btn-sm" disabled={busy} onClick={() => doFail(a)}>
                      Report failure
                    </button>
                  )}
                  {!out && (
                    <button className="btn btn-secondary btn-sm" disabled={busy} onClick={() => doMaintenance(a)}>
                      Maintenance
                    </button>
                  )}
                  {out && (
                    <button className="btn btn-secondary btn-sm" disabled={busy} onClick={() => doRestore(a)}>
                      Restore machine
                    </button>
                  )}
                </div>
              </div>
            );
          })}
          {autoclaves.length === 0 && <p className="empty">No autoclaves found.</p>}
        </div>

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

      {selected && (
        <CycleTable
          autoclave={selected}
          now={now}
          busy={busy}
          onStart={(b) =>
            act(() => startBatch(token, b.batch_id), (r) => `Cycle for batch #${b.batch_id} started at ${fmtTime(r.actual_start)}. Expected to end ${fmtTime(r.expected_end)}.`, {
              confirm: `Confirm that ${contentsLabel(b.contents)} for batch #${b.batch_id} ${b.contents.length === 1 && b.contents[0].quantity === 1 ? "is" : "are"} loaded into ${selected.autoclave_name} and the cycle has been started on the machine.`,
            })
          }
          onComplete={(b) =>
            act(
              () => completeBatch(token, b.batch_id),
              (r) => {
                const op = r.operations?.[0];
                return `Batch #${b.batch_id} marked completed: the load is sterile.` + (op?.new_status === "READY" ? ` Operation #${op.operation_id} is now ready and the scheduler has been notified.` : "");
              },
              { confirm: `Confirm batch #${b.batch_id} completed its full cycle successfully and the load is sterile?` },
            )
          }
        />
      )}

      <ReplanResults report={report} onApprove={approve} approving={busy} approved={approved} />
    </div>
  );
}

function CycleTable({ autoclave, now, busy, onStart, onComplete }) {
  const rows = [
    ...(autoclave.current_batch ? [autoclave.current_batch] : []),
    ...autoclave.upcoming_batches,
    ...autoclave.recent_batches,
  ];
  const inService = autoclave.status === "AVAILABLE";
  const panel = useRef(null);
  // The cycles open below the machine cards: bring them into view on selection.
  useEffect(() => {
    panel.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [autoclave.autoclave_id]);
  return (
    <section ref={panel} className="panel flush enter" style={{ scrollMarginTop: 80 }}>
      <div className="panel-head padded">
        <div>
          <h2>Cycles on {autoclave.autoclave_name}</h2>
          <p className="muted">Current and upcoming cycles, and the last few finished ones.</p>
        </div>
        <StatusBadge status={autoclave.status} />
      </div>
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr>
              <th className="num">Batch</th>
              <th>Operation</th>
              <th>Equipment</th>
              <th>Cycle</th>
              <th>Status</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {rows.map((b) => {
              const end = new Date(b.expected_end).getTime();
              const due = end <= now;
              return (
                <tr key={b.batch_id} className={`row-${b.status.toLowerCase()}`}>
                  <td className="num mono">
                    {b.batch_id}
                    {b.replaces_batch_id && <div className="sub">recovers #{b.replaces_batch_id}</div>}
                  </td>
                  <td>
                    <span className="strong">
                      #{b.operation_id} {b.procedure_name}
                    </span>
                    <div className="sub tabular">Starts {fmtTime(b.scheduled_start)}</div>
                  </td>
                  <td className="equip">
                    {contentsLabel(b.contents)}
                    <div className="sub tabular">
                      Load {b.load}/{b.capacity}
                    </div>
                  </td>
                  <td className="tabular nowrap">
                    {b.status === "RUNNING" ? (
                      <>
                        Started {fmtTime(b.actual_start)}
                        <div className="sub">Expected end {fmtTime(b.expected_end)}</div>
                        <div className={`sub ${due ? "text-warn" : ""}`}>
                          {due ? "Cycle time elapsed: check the batch" : `${minutesBetween(now, end)} min remaining`}
                        </div>
                      </>
                    ) : (
                      <>
                        {fmtRange(b.start_time, b.expected_end)}
                        {b.status === "PLANNED" && (
                          <div className={`sub ${b.on_time ? "text-good" : "text-warn"}`}>
                            {b.on_time ? "Ready by" : "Misses"} {fmtTime(b.deadline)} deadline
                          </div>
                        )}
                        {b.completed_at && <div className="sub">Completed {fmtTime(b.completed_at)}{b.completed_by_name ? ` by ${b.completed_by_name}` : ""}</div>}
                      </>
                    )}
                  </td>
                  <td>
                    <StatusBadge status={b.display_status} />
                    {b.status === "PLANNED" && !b.approved_at && (
                      <div className="sub text-warn">Approve the plan under Operations Scheduled first</div>
                    )}
                    {b.status === "FAILED" && <div className="sub text-bad">Interrupted, not sterile</div>}
                  </td>
                  <td className="actions">
                    {b.status === "PLANNED" && (
                      <button
                        className="btn btn-secondary btn-sm"
                        disabled={busy || !inService || !b.approved_at}
                        title={b.approved_at ? undefined : "Approve this plan under Operations Scheduled first"}
                        onClick={() => onStart(b)}
                      >
                        Start cycle
                      </button>
                    )}
                    {b.status === "RUNNING" && (
                      <button
                        className="btn btn-primary btn-sm"
                        disabled={busy || !due}
                        title={due ? undefined : "Available once the full cycle time has passed"}
                        onClick={() => onComplete(b)}
                      >
                        Mark as completed
                      </button>
                    )}
                  </td>
                </tr>
              );
            })}
            {rows.length === 0 && (
              <tr>
                <td colSpan={6} className="empty">
                  No cycles on this autoclave.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function replanSummary(name, verb, r) {
  const s = r.summary;
  if (!s.affected_batches) return `${name} ${verb}. No batches were affected.`;
  return (
    `${name} ${verb}. ${plural(s.affected_batches, "batch", "batches")} affected: ${s.rerouted} rerouted, ` +
    `${s.no_alternative} without an alternative. Review and approve the revised plan below.`
  );
}
