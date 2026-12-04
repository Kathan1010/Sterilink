import { useCallback, useEffect, useState } from "react";
import {
  fetchNotifications,
  fetchOperations,
  fetchOperationDetail,
  fetchProcedures,
  registerOperation,
} from "./api";
import StatusBadge from "./StatusBadge";
import Notifications from "./Notifications";
import Simulation from "./Simulation";
import EventLog from "./EventLog";
import Assistant from "./Assistant";

export default function Dashboard({ session, onLogout }) {
  const { access_token: token, username, role } = session;
  const canSchedule = role === "ENT_SCHEDULER" || role === "ADMIN";

  const [procedures, setProcedures] = useState([]);
  const [operations, setOperations] = useState([]);
  const [selectedId, setSelectedId] = useState(null);
  const [selectedDetail, setSelectedDetail] = useState(null);

  const [procedureId, setProcedureId] = useState("");
  const [scheduledStart, setScheduledStart] = useState("");
  const [formError, setFormError] = useState(null);
  const [formMessage, setFormMessage] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [tab, setTab] = useState(role === "STERILISATION_STAFF" ? "simulation" : "operations");
  const [notes, setNotes] = useState([]);

  const reloadNotes = useCallback(() => {
    fetchNotifications(token).then(setNotes).catch(() => {});
  }, [token]);

  useEffect(() => {
    reloadNotes();
    const t = setInterval(reloadNotes, 10000);
    return () => clearInterval(t);
  }, [reloadNotes]);

  const unread = notes.filter((n) => !n.acknowledged_at).length;

  async function reloadOperations() {
    const ops = await fetchOperations(token);
    setOperations(ops);
  }

  useEffect(() => {
    fetchProcedures(token).then(setProcedures).catch((e) => setFormError(e.message));
    reloadOperations().catch((e) => setFormError(e.message));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (selectedId == null) {
      setSelectedDetail(null);
      return;
    }
    fetchOperationDetail(token, selectedId).then(setSelectedDetail).catch(() => setSelectedDetail(null));
  }, [selectedId, token]);

  async function handleSubmit(e) {
    e.preventDefault();
    setFormError(null);
    setFormMessage(null);
    setSubmitting(true);
    try {
      const isoStart = new Date(scheduledStart).toISOString();
      const result = await registerOperation(token, Number(procedureId), isoStart);
      await reloadOperations();
      reloadNotes();
      setSelectedId(result.operation.operation_id);
      if (result.planning_status === "planned" && result.operation.status === "AT_RISK") {
        setFormError(
          `Operation #${result.operation.operation_id} planned with ${result.batches.length} batch(es), ` +
            "but sterile equipment cannot be ready 30 minutes before the start. It is marked AT RISK.",
        );
      } else if (result.planning_status === "planned") {
        setFormMessage(
          `Operation #${result.operation.operation_id} planned with ${result.batches.length} batch(es). ` +
            "The sterilisation department has been notified.",
        );
      } else {
        setFormError(`Registered, but planning failed: ${result.message}`);
      }
    } catch (err) {
      setFormError(err.message);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="dashboard">
      <header className="topbar">
        <div>
          <strong>Sterilink</strong>
          <span className="role-chip">{role}</span>
        </div>
        <div>
          <span className="user-name">{username}</span>
          <button className="link-button" onClick={onLogout}>
            Log out
          </button>
        </div>
      </header>

      <nav className="tabs">
        <button className={tab === "operations" ? "active" : ""} onClick={() => setTab("operations")}>
          Operations
        </button>
        <button className={tab === "simulation" ? "active" : ""} onClick={() => setTab("simulation")}>
          Sterilisation simulation
        </button>
        <button className={tab === "notifications" ? "active" : ""} onClick={() => setTab("notifications")}>
          Notifications{unread > 0 && <span className="count">{unread}</span>}
        </button>
        <button className={tab === "events" ? "active" : ""} onClick={() => setTab("events")}>
          Event log
        </button>
        <button className={tab === "assistant" ? "active" : ""} onClick={() => setTab("assistant")}>
          Ask the data
        </button>
      </nav>

      {tab === "simulation" && (
        <div className="content wide">
          <Simulation
            token={token}
            role={role}
            onChanged={() => {
              reloadNotes();
              reloadOperations().catch(() => {});
            }}
          />
        </div>
      )}

      {tab === "notifications" && (
        <div className="content">
          <Notifications token={token} role={role} items={notes} onChanged={reloadNotes} />
        </div>
      )}

      {tab === "events" && (
        <div className="content">
          <EventLog token={token} />
        </div>
      )}

      {tab === "assistant" && (
        <div className="content">
          <Assistant token={token} />
        </div>
      )}

      {tab === "operations" && (
      <div className="content">
        {canSchedule && (
          <section className="card">
            <h2>Register operation</h2>
            <form onSubmit={handleSubmit} className="inline-form">
              <label>
                Procedure
                <select value={procedureId} onChange={(e) => setProcedureId(e.target.value)} required>
                  <option value="" disabled>
                    Select a procedure
                  </option>
                  {procedures.map((p) => (
                    <option key={p.procedure_id} value={p.procedure_id}>
                      {p.procedure_name} ({p.duration_min} min)
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Scheduled start
                <input
                  type="datetime-local"
                  value={scheduledStart}
                  onChange={(e) => setScheduledStart(e.target.value)}
                  required
                />
              </label>
              <button type="submit" disabled={submitting}>
                {submitting ? "Planning..." : "Register & plan"}
              </button>
            </form>
            {formError && <div className="error">{formError}</div>}
            {formMessage && <div className="success">{formMessage}</div>}
          </section>
        )}

        <section className="card">
          <h2>Scheduled operations</h2>
          <table>
            <thead>
              <tr>
                <th>#</th>
                <th>Procedure</th>
                <th>Scheduled start</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {operations.map((op) => (
                <tr
                  key={op.operation_id}
                  className={op.operation_id === selectedId ? "selected" : ""}
                  onClick={() => setSelectedId(op.operation_id)}
                >
                  <td>{op.operation_id}</td>
                  <td>{op.procedure_name}</td>
                  <td>{new Date(op.scheduled_start).toLocaleString()}</td>
                  <td>
                    <StatusBadge status={op.status} />
                  </td>
                </tr>
              ))}
              {operations.length === 0 && (
                <tr>
                  <td colSpan={4} className="empty">
                    No operations yet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </section>

        {selectedDetail && (
          <section className="card">
            <h2>
              Batches for operation #{selectedDetail.operation.operation_id} —{" "}
              {selectedDetail.operation.procedure_name}
            </h2>
            <table>
              <thead>
                <tr>
                  <th>Batch</th>
                  <th>Autoclave</th>
                  <th>Start</th>
                  <th>Expected end</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {selectedDetail.batches.map((b) => (
                  <tr key={b.batch_id}>
                    <td>{b.batch_id}</td>
                    <td>{b.autoclave_name}</td>
                    <td>{new Date(b.start_time).toLocaleString()}</td>
                    <td>{new Date(b.expected_end).toLocaleString()}</td>
                    <td>
                      <StatusBadge status={b.status} />
                    </td>
                  </tr>
                ))}
                {selectedDetail.batches.length === 0 && (
                  <tr>
                    <td colSpan={5} className="empty">
                      No batches planned{selectedDetail.message ? ` — ${selectedDetail.message}` : ""}.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </section>
        )}
      </div>
      )}
    </div>
  );
}
