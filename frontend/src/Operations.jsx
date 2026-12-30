import { useCallback, useEffect, useState } from "react";
import {
  cancelOperation,
  completeOperation,
  fetchOperationDetail,
  fetchOperations,
  fetchPatients,
  fetchProcedureRequirements,
  fetchProcedures,
  registerOperation,
  startOperation,
} from "./api";
import StatusBadge from "./StatusBadge";
import { PageHead } from "./ui";
import { CycleProgress } from "./SimClock";
import { usePollMs } from "./clock";
import { contentsLabel, fmtDateTime, fmtTime, localInputNow, plural } from "./format";

const POLL_MS = 10000;

// ENT scheduler: register operations and track them through sterilisation
// (Planned -> Ready) and the surgery itself (In progress -> Completed).
export default function Operations({ token, onChanged }) {
  const [procedures, setProcedures] = useState([]);
  const [patients, setPatients] = useState([]);
  const [operations, setOperations] = useState([]);
  const [loadError, setLoadError] = useState(null);
  const [selectedId, setSelectedId] = useState(null);

  const [procedureId, setProcedureId] = useState("");
  const [patientChoice, setPatientChoice] = useState("");
  const [patientName, setPatientName] = useState("");
  const [patientNumber, setPatientNumber] = useState("");
  const [patientLoadError, setPatientLoadError] = useState(null);
  const [requirements, setRequirements] = useState(null);
  const [scheduledStart, setScheduledStart] = useState("");
  const [result, setResult] = useState(null);
  const [submitting, setSubmitting] = useState(false);

  const pollMs = usePollMs(POLL_MS);
  const reloadOperations = useCallback(async () => {
    const ops = await fetchOperations(token);
    setOperations(ops);
    setLoadError(null);
  }, [token]);

  useEffect(() => {
    fetchProcedures(token).then(setProcedures).catch((e) => setLoadError(e.message));
    reloadOperations().catch((e) => setLoadError(e.message));
    // Operation statuses change when staff run cycles or an autoclave fails.
    const t = setInterval(() => reloadOperations().catch(() => {}), pollMs);
    return () => clearInterval(t);
  }, [token, reloadOperations, pollMs]);

  useEffect(() => {
    if (!procedureId) return;
    let live = true;
    fetchProcedureRequirements(token, procedureId)
      .then((items) => live && setRequirements({ procedureId, items }))
      .catch(() => live && setRequirements(null));
    return () => {
      live = false;
    };
  }, [procedureId, token]);

  const reloadPatients = useCallback(() => {
    fetchPatients(token).then((rows) => {
      setPatients(rows);
      setPatientLoadError(null);
    }).catch((e) => setPatientLoadError(e.message));
  }, [token]);

  useEffect(() => {
    reloadPatients();
  }, [reloadPatients]);

  const addingPatient = patientChoice === "new";
  const selectedProcedure = procedures.find((p) => String(p.procedure_id) === String(procedureId));
  const reqItems = requirements?.procedureId === procedureId ? requirements.items : null;

  async function handleSubmit(e) {
    e.preventDefault();
    setResult(null);
    setSubmitting(true);
    try {
      const isoStart = new Date(scheduledStart).toISOString();
      const patient = addingPatient
        ? { new_patient: { full_name: patientName.trim(), patient_number: patientNumber.trim() } }
        : { patient_id: Number(patientChoice) };
      const res = await registerOperation(token, {
        procedure_id: Number(procedureId),
        scheduled_start: isoStart,
        ...patient,
      });
      if (addingPatient) reloadPatients();
      setPatientChoice("");
      setPatientName("");
      setPatientNumber("");
      setProcedureId("");
      setScheduledStart("");
      reloadOperations().catch((e) => setLoadError(e.message));
      onChanged?.();
      setSelectedId(res.operation.operation_id);
      const id = res.operation.operation_id;
      const batches = plural(res.batches.length, "batch", "batches");
      if (res.planning_status === "planned" && res.operation.status === "AT_RISK") {
        setResult({
          tone: "warn",
          text: `Operation #${id} is planned across ${batches}, but sterile equipment can't be ready 30 minutes before it starts. It's marked delayed.`,
        });
      } else if (res.planning_status === "planned") {
        setResult({
          tone: "good",
          text: `Operation #${id} is planned across ${batches}. The sterilisation team has been asked to review and approve the plan.`,
        });
      } else {
        setResult({ tone: "bad", text: `Operation #${id} was registered, but planning failed: ${res.message}` });
      }
    } catch (err) {
      setResult({ tone: "bad", text: err.message });
      if (err.status === 409 && addingPatient) {
        reloadPatients();
        setPatientChoice("");
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="stack-lg enter">
      <PageHead
        title="Operations"
        sub="Every scheduled ENT operation and the sterilisation batches planned for it."
      />

      {loadError && <div className="notice notice-bad">{loadError}</div>}

      <section className="panel">
        <div className="panel-head">
          <h2>Register an operation</h2>
          <p className="muted">Sterilink plans its batches straight away, finishing 30 minutes before the start.</p>
        </div>
        <form onSubmit={handleSubmit} className="stack">
          <div className="form-row">
            <label className="field grow">
              <span>Patient</span>
              <select value={patientChoice} onChange={(e) => setPatientChoice(e.target.value)} required>
                <option value="" disabled>Choose a patient</option>
                <option value="new">Add a new patient</option>
                {patients.map((patient) => (
                  <option key={patient.patient_id} value={patient.patient_id}>
                    {patient.full_name} · {patient.patient_number}
                  </option>
                ))}
              </select>
            </label>
            {addingPatient && (
              <>
                <label className="field grow">
                  <span>Patient name</span>
                  <input value={patientName} onChange={(e) => setPatientName(e.target.value)} maxLength={120} required />
                </label>
                <label className="field grow">
                  <span>Patient ID</span>
                  <input value={patientNumber} onChange={(e) => setPatientNumber(e.target.value)} maxLength={50} required />
                </label>
              </>
            )}
          </div>
          {patientLoadError && (
            <div className="notice notice-bad" role="status">
              Couldn’t load patients. {patientLoadError}{" "}
              <button type="button" className="btn btn-ghost btn-sm" onClick={reloadPatients}>Retry</button>
            </div>
          )}
          <div className="form-row">
            <label className="field grow">
              <span>Procedure</span>
              <select value={procedureId} onChange={(e) => setProcedureId(e.target.value)} required>
                <option value="" disabled>
                  Choose a procedure
                </option>
                {procedures.map((p) => (
                  <option key={p.procedure_id} value={p.procedure_id}>
                    {p.procedure_name} · {p.duration_min} min
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>Starts at</span>
              <input
                type="datetime-local"
                value={scheduledStart}
                min={localInputNow()}
                onChange={(e) => setScheduledStart(e.target.value)}
                required
              />
            </label>
            <button type="submit" className="btn btn-primary" disabled={submitting}>
              {submitting ? "Planning…" : "Register and plan"}
            </button>
          </div>
        </form>

        {selectedProcedure && reqItems && <Requirements items={reqItems} procedure={selectedProcedure} />}

        {result && (
          <div className={`notice notice-${result.tone}`} role="status">
            {result.text}
          </div>
        )}
      </section>

      <OperationsTable
        token={token}
        operations={operations}
        selectedId={selectedId}
        onSelect={setSelectedId}
        emptyText="No operations yet. Register one above to get started."
        actions
        onChanged={() => {
          reloadOperations().catch(() => {});
          onChanged?.();
        }}
      />
    </div>
  );
}

// Table of operations with a detail panel for the selected one. Shared by the
// scheduler's Operations tab and the admin's Operations overview.
export function OperationsTable({ token, operations, selectedId, onSelect, emptyText, actions, onChanged, title, extraColumns }) {
  const [detail, setDetail] = useState(null);

  useEffect(() => {
    if (selectedId == null) return;
    let live = true;
    fetchOperationDetail(token, selectedId)
      .then((d) => live && setDetail(d))
      .catch(() => live && setDetail(null));
    return () => {
      live = false;
    };
  }, [selectedId, token, operations]);

  const shown = detail?.operation.operation_id === selectedId ? detail : null;

  return (
    <div className={`ops-layout ${shown ? "has-detail" : ""}`}>
      <section className="panel flush">
        <div className="panel-head padded">
          <h2>{title || "Scheduled operations"}</h2>
          <span className="muted tabular">{plural(operations.length, "operation", "operations")}</span>
        </div>
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th className="num">#</th>
                <th>Procedure</th>
                <th>Starts</th>
                {extraColumns && <th>Scheduled by</th>}
                <th>Sterilisation</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {operations.map((op) => (
                <tr
                  key={op.operation_id}
                  className={`clickable ${op.operation_id === selectedId ? "selected" : ""}`}
                  onClick={() => onSelect(op.operation_id === selectedId ? null : op.operation_id)}
                >
                  <td className="num mono">{op.operation_id}</td>
                  <td className="strong">{op.procedure_name}</td>
                  <td className="tabular nowrap">{fmtDateTime(op.scheduled_start)}</td>
                  {extraColumns && <td>{op.scheduled_by}</td>}
                  <td className="tabular">
                    <PlanProgress op={op} />
                  </td>
                  <td>
                    <StatusBadge status={op.status} />
                  </td>
                </tr>
              ))}
              {operations.length === 0 && (
                <tr>
                  <td colSpan={extraColumns ? 6 : 5} className="empty">
                    {emptyText}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      {shown && (
        <OperationDetail
          token={token}
          detail={shown}
          actions={actions}
          onClose={() => onSelect(null)}
          onChanged={onChanged}
        />
      )}
    </div>
  );
}

export function PlanProgress({ op }) {
  if (!op.batch_count && !op.unresolved_batches) return <span className="muted">No plan</span>;
  return (
    <>
      {op.completed_batches}/{op.batch_count} batches done
      {op.unresolved_batches > 0 && <div className="sub text-bad">{plural(op.unresolved_batches, "batch needs", "batches need")} a machine</div>}
      {op.unresolved_batches === 0 && op.pending_approval > 0 && <div className="sub text-warn">Awaiting staff approval</div>}
    </>
  );
}

export function Requirements({ items, procedure }) {
  if (!items.length) {
    return <div className="notice notice-warn">{procedure.procedure_name} has no equipment requirements defined, so it can't be planned.</div>;
  }
  const byProcess = items.reduce((acc, r) => {
    (acc[r.process_name] ||= []).push(r);
    return acc;
  }, {});
  return (
    <div className="requirements">
      <span className="eyebrow">Equipment to sterilise</span>
      <div className="req-groups">
        {Object.entries(byProcess).map(([process, rows]) => (
          <div key={process} className="req-group">
            <div className="req-process">
              {process} <span className="muted">· {rows[0].duration_min} min cycle</span>
            </div>
            <ul>
              {rows.map((r) => (
                <li key={r.equipment_id}>
                  <span className="tabular qty">{r.quantity}×</span> {r.equipment_name}
                  <span className="tag">{r.category === "LINEN" ? "Linen" : "Instrument"}</span>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </div>
  );
}

function OperationDetail({ token, detail, onClose, actions, onChanged }) {
  const op = detail.operation;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  async function act(fn, confirmText) {
    if (confirmText && !window.confirm(confirmText)) return;
    setBusy(true);
    setError(null);
    try {
      await fn(token, op.operation_id);
      onChanged?.();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  const canCancel = ["SCHEDULED", "PLANNED", "READY", "AT_RISK", "DELAYED"].includes(op.status);

  return (
    <section className="panel flush detail enter" aria-label={`Operation ${op.operation_id}`}>
      <div className="panel-head padded">
        <div>
          <span className="eyebrow mono">Operation #{op.operation_id}</span>
          <h2>{op.procedure_name}</h2>
          {actions && (
            <p className="muted">
              {detail.patient ? `Patient: ${detail.patient.full_name} · ${detail.patient.patient_number}` : "No patient linked"}
            </p>
          )}
          <p className="muted tabular">
            Starts {fmtDateTime(op.scheduled_start)} · <StatusBadge status={op.status} />
          </p>
          <p className="sub tabular">
            Sterile equipment needed by {fmtTime(op.ready_deadline)}
            {op.expected_ready ? ` · expected ready ${fmtTime(op.expected_ready)}` : ""}
          </p>
        </div>
        <button className="btn btn-ghost btn-sm" onClick={onClose} aria-label="Close details">
          Close
        </button>
      </div>

      {actions && (
        <div className="panel-head padded">
          <div className="btn-row">
            {op.status === "READY" && (
              <button className="btn btn-primary btn-sm" disabled={busy} onClick={() => act(startOperation)}>
                Start operation
              </button>
            )}
            {op.status === "IN_PROGRESS" && (
              <button className="btn btn-primary btn-sm" disabled={busy} onClick={() => act(completeOperation)}>
                Mark operation completed
              </button>
            )}
            {canCancel && (
              <button
                className="btn btn-ghost btn-sm"
                disabled={busy}
                onClick={() => act(cancelOperation, `Cancel operation #${op.operation_id}? Its planned sterilisation batches will be released.`)}
              >
                Cancel operation
              </button>
            )}
          </div>
          <span className="sub">
            {op.status === "READY"
              ? "All sterilisation batches are completed and confirmed."
              : op.status === "IN_PROGRESS"
                ? "Surgery under way."
                : ["PLANNED", "AT_RISK", "SCHEDULED"].includes(op.status)
                  ? "The operation can start once all its batches are sterilised (Ready)."
                  : ""}
          </span>
        </div>
      )}
      {error && (
        <div className="notice notice-bad" role="alert">
          {error}
        </div>
      )}

      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr>
              <th className="num">Batch</th>
              <th>Equipment</th>
              <th>Autoclave</th>
              <th>Cycle</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {detail.batches.map((b) => (
              <tr key={b.batch_id} className={`row-${b.status.toLowerCase()}`}>
                <td className="num mono">
                  {b.batch_id}
                  {b.replaces_batch_id && <div className="sub">recovers #{b.replaces_batch_id}</div>}
                </td>
                <td className="equip">{contentsLabel(b.contents)}</td>
                <td>{b.autoclave_name}</td>
                <td className="tabular nowrap">
                  {fmtTime(b.start_time)} – {fmtTime(b.expected_end)}
                  {b.actual_start && <div className="sub">Started {fmtTime(b.actual_start)}{b.started_by_name ? ` by ${b.started_by_name}` : ""}</div>}
                  {b.completed_at && <div className="sub">Completed {fmtTime(b.completed_at)}{b.completed_by_name ? ` by ${b.completed_by_name}` : ""}</div>}
                  {b.status === "RUNNING" && <CycleProgress start={b.actual_start || b.start_time} end={b.expected_end} />}
                </td>
                <td>
                  <StatusBadge status={b.display_status || b.status} />
                  {b.status === "PLANNED" && (
                    <div className="sub">{b.approved_at ? `Approved${b.approved_by_name ? ` by ${b.approved_by_name}` : ""}` : "Awaiting approval"}</div>
                  )}
                  {b.status === "FAILED" && <div className="sub text-bad">Interrupted, not sterile</div>}
                </td>
              </tr>
            ))}
            {detail.batches.length === 0 && (
              <tr>
                <td colSpan={5} className="empty">
                  No batches planned{detail.message ? `: ${detail.message}` : "."}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
