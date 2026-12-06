import StatusBadge from "./StatusBadge";
import { contentsLabel, fmtRange, fmtTime } from "./format";

// Result of a machine failure / maintenance / restore: which batches were
// affected, which compatible autoclaves were checked, the revised plan, and
// which operations are still on schedule.
export function ReplanResults({ report, onApprove, approving, approved }) {
  if (!report) {
    return (
      <section className="panel">
        <div className="panel-head">
          <h2>Replanning</h2>
        </div>
        <p className="empty-inline">No replanning yet. When a machine failure is reported, the affected batches, the alternatives checked and the revised plan appear here.</p>
      </section>
    );
  }
  const s = report.summary;
  const onSchedule = report.operations.filter((o) => o.on_schedule);
  const atRisk = report.operations.filter((o) => !o.on_schedule);
  const eventLabel = { FAILURE: "failed", MAINTENANCE: "went into maintenance", RESTORED: "was restored" }[report.event];
  // Operations that got a new (unapproved) cycle in this revised plan.
  const revisedOps = [...new Set(report.batches.filter((b) => b.outcome === "REROUTED").map((b) => b.operation_id))];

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
        <Stat label="Delayed" value={s.operations_at_risk} tone={s.operations_at_risk ? "warn" : undefined} />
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

      {revisedOps.length > 0 && onApprove && (
        <div className="panel-head padded">
          <div>
            <h3>Review and approve the revised plan</h3>
            <p className="sub">
              New cycles are proposals until approved. You can change their autoclave or time under Operations Scheduled first.
            </p>
          </div>
          <div className="btn-row">
            {revisedOps.map((id) =>
              approved?.includes(id) ? (
                <span key={id} className="status tone-good">
                  Op #{id} approved
                </span>
              ) : (
                <button key={id} className="btn btn-primary btn-sm" disabled={approving} onClick={() => onApprove(id)}>
                  Approve plan for op #{id}
                </button>
              ),
            )}
          </div>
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
              Delayed <span className="muted tabular">{atRisk.length}</span>
            </h3>
            {atRisk.map((o) => (
              <OpLine key={o.operation_id} o={o} />
            ))}
            {atRisk.length === 0 && <p className="muted">None, so no delay alert went to the scheduler.</p>}
            {atRisk.length > 0 && (
              <p className="sub">The scheduler got a delay alert. Operations aren't rescheduled automatically.</p>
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
