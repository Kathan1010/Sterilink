import { Fragment, useCallback, useEffect, useState } from "react";
import {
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
import { CycleProgress } from "./SimClock";
import { usePollMs, useSimNow } from "./clock";

const POLL_MS = 10000;

function minutesBetween(a, b) {
  return Math.max(0, Math.ceil((b - a) / 60000));
}

const isDue = (b, now) => new Date(b.expected_end).getTime() <= now;
const outOfService = (a) => a.status === "FAILED" || a.status === "MAINTENANCE";

// Sterilisation staff: one row per autoclave (status, what is running, what is
// next) that opens to show its cycles and the physical confirmations (loaded
// and started, completed and checked, machine failed, machine restored).
// Reviewing and approving plans happens under Operations Scheduled.
export default function Autoclaves({ token, onChanged, onNavigate }) {
  const [state, setState] = useState(null);
  const [report, setReport] = useState(null);
  const [openId, setOpenId] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null); // { text, review }
  const now = useSimNow();
  const pollMs = usePollMs(POLL_MS);

  const reload = useCallback(async () => {
    const s = await fetchAutoclaves(token);
    setState(s);
    return s;
  }, [token]);

  useEffect(() => {
    reload().catch((e) => setError(e.message));
    fetchLatestReplan(token).then(setReport).catch(() => {});
    const t = setInterval(() => reload().catch(() => {}), pollMs);
    return () => clearInterval(t);
  }, [reload, token, pollMs]);

  async function act(fn, successText, { confirm } = {}) {
    if (confirm && !window.confirm(confirm)) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const result = await fn();
      if (result && result.summary) setReport(result);
      const text = typeof successText === "function" ? successText(result) : successText;
      setNotice({ text, review: Boolean(result?.summary?.rerouted) });
      await reload();
      onChanged?.();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  const autoclaves = state?.autoclaves ?? [];

  const doFail = (ac) =>
    act(() => reportFailure(token, ac.autoclave_id), (r) => replanSummary(ac.autoclave_name, "reported as not working", r), {
      confirm: `Report ${ac.autoclave_name} as not working? A running cycle on it will be marked failed (its load is not sterile) and its cycles will be moved to other autoclaves.`,
    });
  const doMaintenance = (ac) =>
    act(() => startMaintenance(token, ac.autoclave_id), (r) => replanSummary(ac.autoclave_name, "taken into maintenance", r), {
      confirm: `Take ${ac.autoclave_name} into maintenance? Its cycles will be moved to other autoclaves.`,
    });
  const doRestore = (ac) =>
    act(
      () => restoreMachine(token, ac.autoclave_id),
      (r) =>
        `${ac.autoclave_name} is back in service.` +
        (r.batches.length ? ` ${plural(r.batches.length, "cycle that had nowhere to go was", "cycles that had nowhere to go were")} planned again.` : ""),
      { confirm: `Confirm ${ac.autoclave_name} has been repaired or maintained and is safe to use again?` },
    );
  const doStart = (ac, b) =>
    act(
      () => startBatch(token, b.batch_id),
      (r) => `Cycle for ${b.procedure_name} started on ${ac.autoclave_name} at ${fmtTime(r.actual_start)}. It should finish at ${fmtTime(r.expected_end)}.`,
      {
        confirm: `Confirm that ${contentsLabel(b.contents)} for ${b.procedure_name} (batch ${b.batch_id}) ${loadedVerb(b)} loaded into ${ac.autoclave_name} and the cycle has been started on the machine.`,
      },
    );
  const doComplete = (ac, b) =>
    act(
      () => completeBatch(token, b.batch_id),
      (r) => {
        const op = r.operations?.[0];
        return (
          `Cycle for ${b.procedure_name} marked completed: the load is sterile.` +
          (op?.new_status === "READY" ? " The operation's equipment is ready and the scheduler has been told." : "")
        );
      },
      { confirm: `Confirm the cycle for ${b.procedure_name} (batch ${b.batch_id}) on ${ac.autoclave_name} ran its full time and the load is sterile?` },
    );

  return (
    <div className="stack-lg enter">
      <PageHead title="Autoclave" sub="Start a cycle once the equipment is loaded. Mark it completed after you've checked it.">
        <div className="refresh">
          <span className="muted tabular">Updated {state ? fmtTime(state.now) : "–"}</span>
          <button className="btn btn-ghost btn-sm" onClick={() => reload().catch((e) => setError(e.message))}>
            Refresh
          </button>
        </div>
      </PageHead>

      {error && (
        <div className="notice notice-bad" role="alert">
          {error}
        </div>
      )}
      {notice && (
        <div className="notice notice-good ac-notice" role="status">
          <span>{notice.text}</span>
          {notice.review && onNavigate && (
            <button className="btn btn-secondary btn-sm" onClick={() => onNavigate("scheduled")}>
              Open Operations Scheduled
            </button>
          )}
        </div>
      )}

      <section className="panel flush">
        <div className="table-wrap">
          <table className="table ac-table">
            <thead>
              <tr>
                <th>Autoclave</th>
                <th>Status</th>
                <th>Current batch</th>
                <th>Next cycle</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {autoclaves.map((a) => {
                const open = a.autoclave_id === openId;
                const toggle = () => setOpenId(open ? null : a.autoclave_id);
                return (
                  <Fragment key={a.autoclave_id}>
                    <tr
                      className={`clickable ac-row ${open ? "selected" : ""}`}
                      tabIndex={0}
                      aria-expanded={open}
                      onClick={toggle}
                      onKeyDown={(e) => {
                        if (e.target === e.currentTarget && (e.key === "Enter" || e.key === " ")) {
                          e.preventDefault();
                          toggle();
                        }
                      }}
                    >
                      <td>
                        <span className="ac-name">
                          <svg className={`ac-chevron ${open ? "open" : ""}`} viewBox="0 0 16 16" aria-hidden="true">
                            <path d="M6 3.5 10.5 8 6 12.5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
                          </svg>
                          <span className="strong">{a.autoclave_name}</span>
                        </span>
                      </td>
                      <td>
                        <StatusBadge status={a.status} />
                      </td>
                      <td>
                        <CurrentCell a={a} now={now} />
                      </td>
                      <td>
                        <NextCell a={a} />
                      </td>
                      <td className="actions" onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
                        {outOfService(a) ? (
                          <button className="btn btn-secondary btn-sm" disabled={busy} onClick={() => doRestore(a)}>
                            Restore machine
                          </button>
                        ) : (
                          <button className="btn btn-ghost btn-sm ac-fail" disabled={busy} onClick={() => doFail(a)}>
                            Report failure
                          </button>
                        )}
                      </td>
                    </tr>
                    {open && (
                      <tr className="ac-detail-row">
                        <td colSpan={5}>
                          <AutoclaveDetail
                            a={a}
                            now={now}
                            busy={busy}
                            onStart={(b) => doStart(a, b)}
                            onComplete={(b) => doComplete(a, b)}
                            onMaintenance={() => doMaintenance(a)}
                            onNavigate={onNavigate}
                          />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
              {autoclaves.length === 0 && (
                <tr>
                  <td colSpan={5} className="empty">
                    {state ? "No autoclaves found." : "Loading…"}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      {report?.summary?.affected_batches > 0 && (
        <details className="candidates ac-replan">
          <summary>What changed after the last machine problem</summary>
          <ReplanResults report={report} />
        </details>
      )}
    </div>
  );
}

function CurrentCell({ a, now }) {
  const b = a.current_batch;
  if (!b) return <span className="muted">–</span>;
  return (
    <>
      <span className="text-strong">{b.procedure_name}</span>
      {isDue(b, now) ? (
        <div className="sub text-warn">Cycle finished: check the load</div>
      ) : (
        <div className="sub tabular">Ends {fmtTime(b.expected_end)}</div>
      )}
      <CycleProgress start={b.actual_start || b.start_time} end={b.expected_end} label={false} />
    </>
  );
}

function NextCell({ a }) {
  const b = a.upcoming_batches[0];
  if (!b) return <span className="muted">Nothing scheduled</span>;
  return (
    <>
      <span className="text-strong">{b.procedure_name}</span>
      <div className="sub tabular">
        {fmtTime(b.start_time)}
        {!b.approved_at && <span className="text-warn"> · waiting for approval</span>}
      </div>
    </>
  );
}

function AutoclaveDetail({ a, now, busy, onStart, onComplete, onMaintenance, onNavigate }) {
  const active = [...(a.current_batch ? [a.current_batch] : []), ...a.upcoming_batches];
  const finished = a.recent_batches;
  const unapproved = active.filter((b) => b.status === "PLANNED" && !b.approved_at).length;
  const inService = a.status === "AVAILABLE";
  return (
    <div className="ac-detail">
      <div className="ac-detail-head">
        <span className="sub tabular">
          {a.process_name} · {Number(a.temperature_c)}°C · {a.duration_min} min cycle · holds {a.capacity}
        </span>
        {!outOfService(a) && (
          <button className="btn btn-ghost btn-sm" disabled={busy} onClick={onMaintenance}>
            Take into maintenance
          </button>
        )}
      </div>

      {outOfService(a) && (
        <p className="sub text-warn">
          {a.status === "FAILED" ? "Not working." : "In maintenance."} Its cycles have been moved to other autoclaves. Restore it
          once it's safe to use.
        </p>
      )}

      {unapproved > 0 && (
        <p className="sub text-warn">
          {plural(unapproved, "cycle needs", "cycles need")} approval before {unapproved === 1 ? "it" : "they"} can start.{" "}
          {onNavigate ? (
            <button className="link-btn" onClick={() => onNavigate("scheduled")}>
              Review in Operations Scheduled
            </button>
          ) : (
            "Review it in Operations Scheduled."
          )}
        </p>
      )}

      {active.length > 0 ? (
        <ul className="ac-cycles">
          {active.map((b) => (
            <CycleItem
              key={b.batch_id}
              b={b}
              now={now}
              busy={busy}
              inService={inService}
              machineStatus={a.status}
              onStart={onStart}
              onComplete={onComplete}
            />
          ))}
        </ul>
      ) : (
        <p className="empty-inline">No cycles planned on this autoclave.</p>
      )}

      {finished.length > 0 && (
        <details className="candidates">
          <summary>Earlier cycles ({finished.length})</summary>
          <ul className="ac-cycles">
            {finished.map((b) => (
              <CycleItem key={b.batch_id} b={b} now={now} />
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function CycleItem({ b, now, busy, inService, machineStatus, onStart, onComplete }) {
  const due = isDue(b, now);
  const running = b.status === "RUNNING";
  const planned = b.status === "PLANNED";
  return (
    <li className={`ac-cycle-item ${running ? "running" : ""}`}>
      <div>
        <StatusBadge status={b.display_status} />
      </div>
      <div>
        <span className="text-strong">{b.procedure_name}</span>
        <div className="sub tabular">Operation at {fmtTime(b.scheduled_start)}</div>
      </div>
      <div>
        <span className="muted">{contentsLabel(b.contents)}</span>
        <div className="sub tabular">
          Batch {b.batch_id}
          {b.replaces_batch_id && " · moved from another autoclave"}
        </div>
      </div>
      <div className="tabular">
        <span className="muted">{running ? `${fmtTime(b.actual_start)} – ${fmtTime(b.expected_end)}` : fmtRange(b.start_time, b.expected_end)}</span>
        {running && (
          <>
            <div className={`sub ${due ? "text-warn" : ""}`}>{due ? "Cycle finished: check the load" : `${minutesBetween(now, new Date(b.expected_end).getTime())} min left`}</div>
            <CycleProgress start={b.actual_start || b.start_time} end={b.expected_end} label={false} />
          </>
        )}
        {planned && !b.on_time && <div className="sub text-warn">Misses the {fmtTime(b.deadline)} deadline</div>}
        {b.completed_at && (
          <div className="sub">
            Completed {fmtTime(b.completed_at)}
            {b.completed_by_name ? ` by ${b.completed_by_name}` : ""}
          </div>
        )}
        {b.status === "FAILED" && <div className="sub text-bad">Interrupted, not sterile</div>}
      </div>
      <div className="ac-cycle-action">
        {planned && onStart && (
          <>
            <button className="btn btn-primary btn-sm" disabled={busy || !inService || !b.approved_at} onClick={() => onStart(b)}>
              Start cycle
            </button>
            {!b.approved_at ? (
              <div className="sub text-warn">Needs approval</div>
            ) : (
              !inService && <div className="sub">{outOfServiceHint(machineStatus)}</div>
            )}
          </>
        )}
        {running && onComplete && (
          <>
            <button className="btn btn-primary btn-sm" disabled={busy || !due} onClick={() => onComplete(b)}>
              Mark as completed
            </button>
            {!due && <div className="sub tabular">Available at {fmtTime(b.expected_end)}</div>}
          </>
        )}
      </div>
    </li>
  );
}

function outOfServiceHint(status) {
  if (status === "RUNNING") return "After the current cycle";
  return "Restore the machine first";
}

function loadedVerb(b) {
  return b.contents.length === 1 && b.contents[0].quantity === 1 ? "is" : "are";
}

function replanSummary(name, verb, r) {
  const s = r.summary;
  if (!s.affected_batches) return `${name} ${verb}. No cycles were affected.`;
  let text = `${name} ${verb}. ${plural(s.affected_batches, "cycle was", "cycles were")} affected`;
  if (s.rerouted) text += `: ${s.rerouted} moved to another autoclave`;
  if (s.no_alternative) text += `${s.rerouted ? "," : ":"} ${s.no_alternative} with nowhere to go yet`;
  text += ".";
  if (s.rerouted) text += " Review and approve the new plan in Operations Scheduled.";
  return text;
}
