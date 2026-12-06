import { Fragment, useCallback, useEffect, useState } from "react";
import { approvePlan, fetchBatchOptions, fetchOperationDetail, fetchOperations, reassignBatch } from "./api";
import StatusBadge from "./StatusBadge";
import { PlanProgress, Requirements } from "./Operations";
import { contentsLabel, fmtDateTime, fmtRange, fmtTime, isoToLocal, plural } from "./format";
import { PageHead } from "./ui";
import { CycleProgress } from "./SimClock";
import { usePollMs } from "./clock";

const POLL_MS = 10000;

// Sterilisation staff: upcoming operations, their required equipment and the
// proposed plan, which staff can change and must approve before any cycle
// on it can start.
export default function StaffOperations({ token, onChanged }) {
  const [operations, setOperations] = useState([]);
  const [error, setError] = useState(null);
  const [expanded, setExpanded] = useState(null);

  const pollMs = usePollMs(POLL_MS);
  const reload = useCallback(async () => {
    setOperations(await fetchOperations(token, { upcoming: true }));
    setError(null);
  }, [token]);

  useEffect(() => {
    reload().catch((e) => setError(e.message));
    const t = setInterval(() => reload().catch(() => {}), pollMs);
    return () => clearInterval(t);
  }, [reload, pollMs]);

  const awaiting = operations.filter((o) => o.pending_approval > 0 || o.unresolved_batches > 0).length;

  return (
    <div className="stack-lg enter">
      <PageHead
        title="Operations Scheduled"
        sub="Upcoming operations and their sterilisation plans. Review each plan, change assignments if needed, then approve it. Approving doesn't start anything: start each cycle from the Autoclave tab once the equipment is loaded."
      >
        <span className="muted tabular">{awaiting ? `${plural(awaiting, "plan", "plans")} to review` : "All plans approved"}</span>
      </PageHead>

      {error && (
        <div className="notice notice-bad" role="alert">
          {error}
        </div>
      )}

      <section className="panel flush">
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th className="num">#</th>
                <th>Procedure</th>
                <th>Starts</th>
                <th>Sterilisation</th>
                <th>Plan</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {operations.map((op) => {
                const open = expanded === op.operation_id;
                return (
                  <Fragment key={op.operation_id}>
                    <tr
                      className={`clickable ${open ? "selected" : ""}`}
                      onClick={() => setExpanded(open ? null : op.operation_id)}
                      aria-expanded={open}
                    >
                      <td className="num mono">{op.operation_id}</td>
                      <td className="strong">{op.procedure_name}</td>
                      <td className="tabular nowrap">{fmtDateTime(op.scheduled_start)}</td>
                      <td className="tabular">
                        <PlanProgress op={op} />
                      </td>
                      <td>
                        <PlanState op={op} />
                      </td>
                      <td>
                        <StatusBadge status={op.status} />
                      </td>
                    </tr>
                    {open && (
                      <tr>
                        <td colSpan={6} style={{ background: "var(--surface-2)" }}>
                          <OperationPlan
                            token={token}
                            operationId={op.operation_id}
                            summary={op}
                            onChanged={() => {
                              reload().catch(() => {});
                              onChanged?.();
                            }}
                          />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
              {operations.length === 0 && (
                <tr>
                  <td colSpan={6} className="empty">
                    No upcoming operations.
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

function PlanState({ op }) {
  if (op.unresolved_batches > 0) return <span className="status tone-bad">Needs assignment</span>;
  if (op.pending_approval > 0) return <span className="status tone-warn">Awaiting approval</span>;
  if (op.batch_count > 0) return <span className="status tone-good">Approved</span>;
  return <span className="muted">No plan</span>;
}

function OperationPlan({ token, operationId, summary, onChanged }) {
  const [detail, setDetail] = useState(null);
  const [editing, setEditing] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);

  const load = useCallback(() => {
    fetchOperationDetail(token, operationId)
      .then(setDetail)
      .catch((e) => setError(e.message));
  }, [token, operationId]);

  // Re-read when the summary row changes (polling picks up others' changes).
  useEffect(load, [load, summary]);

  async function approve() {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const r = await approvePlan(token, operationId);
      setNotice(`Plan approved (${plural(r.approved_batch_ids.length, "batch", "batches")}). The cycles can be started from the Autoclave tab once loaded.`);
      load();
      onChanged();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  if (!detail) return <p className="muted">Loading plan…</p>;
  const op = detail.operation;
  const procedure = { procedure_name: op.procedure_name };
  const visible = detail.batches.filter((b) => b.status !== "CANCELLED");
  const canApprove = op.pending_approval > 0 && op.unresolved_batches === 0;

  return (
    <div className="stack">
      <Requirements items={detail.requirements} procedure={procedure} />

      <div className="panel flush">
        <div className="panel-head padded">
          <div>
            <h3>Sterilisation plan</h3>
            <p className="sub tabular">
              Sterile equipment needed by {fmtTime(op.ready_deadline)} (30 min before the {fmtTime(op.scheduled_start)} start)
            </p>
          </div>
          <div className="btn-row">
            {canApprove ? (
              <button className="btn btn-primary btn-sm" disabled={busy} onClick={approve}>
                Approve plan
              </button>
            ) : op.unresolved_batches > 0 ? (
              <span className="sub text-bad">Assign every batch to a machine before approving</span>
            ) : (
              op.batch_count > 0 && <span className="status tone-good">Plan approved</span>
            )}
          </div>
        </div>
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th className="num">Batch</th>
                <th>Equipment</th>
                <th>Autoclave</th>
                <th>Cycle</th>
                <th>Status</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {visible.map((b) => {
                const assignable = b.status === "PLANNED" || (["AFFECTED", "FAILED"].includes(b.status) && !b.replaced_by_batch_id);
                return (
                  <Fragment key={b.batch_id}>
                    <tr className={`row-${b.status.toLowerCase()}`}>
                      <td className="num mono">
                        {b.batch_id}
                        {b.replaces_batch_id && <div className="sub">recovers #{b.replaces_batch_id}</div>}
                      </td>
                      <td className="equip">
                        {contentsLabel(b.contents)}
                        <div className="sub tabular">
                          {b.process_name} · load {b.load}/{b.capacity}
                        </div>
                      </td>
                      <td>{b.autoclave_name}</td>
                      <td className="tabular nowrap">
                        {fmtRange(b.start_time, b.expected_end)}
                        {b.status === "RUNNING" && <CycleProgress start={b.actual_start || b.start_time} end={b.expected_end} />}
                      </td>
                      <td>
                        <StatusBadge status={b.display_status} />
                        {b.status === "PLANNED" && (
                          <div className={`sub ${b.approved_at ? "" : "text-warn"}`}>
                            {b.approved_at ? `Approved${b.approved_by_name ? ` by ${b.approved_by_name}` : ""}` : "Not approved"}
                          </div>
                        )}
                        {b.status === "FAILED" && <div className="sub text-bad">Interrupted, not sterile</div>}
                        {b.replaced_by_batch_id && <div className="sub">New cycle #{b.replaced_by_batch_id}</div>}
                      </td>
                      <td className="actions">
                        {assignable && (
                          <button
                            className="btn btn-secondary btn-sm"
                            disabled={busy}
                            onClick={() => setEditing(editing === b.batch_id ? null : b.batch_id)}
                          >
                            {b.status === "PLANNED" ? "Change" : "Assign"}
                          </button>
                        )}
                      </td>
                    </tr>
                    {editing === b.batch_id && (
                      <tr>
                        <td colSpan={6}>
                          <AssignmentEditor
                            token={token}
                            batch={b}
                            onCancel={() => setEditing(null)}
                            onSaved={(r) => {
                              setEditing(null);
                              setNotice(
                                `Batch #${r.batch_id} assigned to ${r.autoclave_name}, ${fmtRange(r.start_time, r.expected_end)}` +
                                  (r.meets_deadline ? "." : ", which misses the ready deadline.") +
                                  " Approve the plan when you're done.",
                              );
                              load();
                              onChanged();
                            }}
                          />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
              {visible.length === 0 && (
                <tr>
                  <td colSpan={6} className="empty">
                    No batches planned.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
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
      </div>
    </div>
  );
}

// Pick an autoclave and start time for one batch. The options list explains
// which machines are incompatible (process, capacity, out of service); the
// backend re-checks compatibility, capacity and conflicts on save.
function AssignmentEditor({ token, batch, onCancel, onSaved }) {
  const [options, setOptions] = useState(null);
  const [autoclaveId, setAutoclaveId] = useState("");
  const [start, setStart] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    fetchBatchOptions(token, batch.batch_id)
      .then((o) => {
        setOptions(o);
        const first = o.options.find((x) => x.compatible && !x.current) || o.options.find((x) => x.current);
        if (first) {
          setAutoclaveId(String(first.autoclave_id));
          setStart(isoToLocal(first.current ? batch.start_time : first.earliest_start));
        }
      })
      .catch((e) => setError(e.message));
  }, [token, batch.batch_id, batch.start_time]);

  const chosen = options?.options.find((o) => String(o.autoclave_id) === autoclaveId);

  function pick(id) {
    setAutoclaveId(id);
    const o = options.options.find((x) => String(x.autoclave_id) === id);
    if (o) setStart(isoToLocal(o.current ? batch.start_time : o.earliest_start));
  }

  async function save(e) {
    e.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const r = await reassignBatch(token, batch.batch_id, Number(autoclaveId), start ? new Date(start).toISOString() : null);
      onSaved(r);
    } catch (err) {
      setError(err.message);
    } finally {
      setSaving(false);
    }
  }

  if (!options) return error ? <div className="notice notice-bad">{error}</div> : <p className="muted">Checking autoclaves…</p>;

  return (
    <form className="stack" onSubmit={save}>
      <div className="form-row">
        <label className="field">
          <span>Autoclave</span>
          <select value={autoclaveId} onChange={(e) => pick(e.target.value)} required>
            {options.options.map((o) => (
              <option key={o.autoclave_id} value={o.autoclave_id} disabled={!o.compatible && !o.current}>
                {o.autoclave_name} · {o.process_name} · cap {o.capacity}
                {o.current ? " (current)" : ""}
                {!o.compatible ? ` · ${o.reason}` : o.earliest_start ? ` · free from ${fmtTime(o.earliest_start)}` : ""}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>Cycle starts at</span>
          <input type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} required />
        </label>
        <div className="btn-row">
          <button type="submit" className="btn btn-primary" disabled={saving || !chosen || (!chosen.compatible && !chosen.current)}>
            {saving ? "Checking…" : "Save assignment"}
          </button>
          <button type="button" className="btn btn-ghost" onClick={onCancel}>
            Cancel
          </button>
        </div>
      </div>
      <p className="sub">
        {options.process_name} cycle of {options.duration_min} min, load {options.load}. Must finish by {fmtTime(options.deadline)} to be on time.
        {chosen?.earliest_start && !chosen.current && ` Earliest free slot on ${chosen.autoclave_name}: ${fmtRange(chosen.earliest_start, chosen.earliest_end)}${chosen.meets_deadline ? "" : " (late)"}.`}
      </p>
      {error && (
        <div className="notice notice-bad" role="alert">
          {error}
        </div>
      )}
    </form>
  );
}
