import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchNotifications,
  fetchOperations,
  fetchOperationDetail,
  fetchProcedureRequirements,
  fetchProcedures,
  registerOperation,
} from "./api";
import StatusBadge from "./StatusBadge";
import Notifications from "./Notifications";
import Simulation from "./Simulation";
import EventLog from "./EventLog";
import Assistant from "./Assistant";
import { Logo, PageHead } from "./ui";
import { ROLE_LABELS, fmtDateTime, fmtTime, localInputNow } from "./format";

const POLL_MS = 10000;

export default function Dashboard({ session, onLogout }) {
  const { access_token: token, username, role } = session;
  const canSchedule = role === "ENT_SCHEDULER" || role === "ADMIN";

  const [procedures, setProcedures] = useState([]);
  const [operations, setOperations] = useState([]);
  const [loadError, setLoadError] = useState(null);
  const [selectedId, setSelectedId] = useState(null);
  const [selectedDetail, setSelectedDetail] = useState(null);

  const [procedureId, setProcedureId] = useState("");
  const [requirements, setRequirements] = useState(null);
  const [scheduledStart, setScheduledStart] = useState("");
  const [result, setResult] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [tab, setTab] = useState(role === "STERILISATION_STAFF" ? "simulation" : "operations");
  const [notes, setNotes] = useState([]);

  const reloadNotes = useCallback(() => {
    fetchNotifications(token).then(setNotes).catch(() => {});
  }, [token]);

  const reloadOperations = useCallback(async () => {
    const ops = await fetchOperations(token);
    setOperations(ops);
    setLoadError(null);
  }, [token]);

  useEffect(() => {
    reloadNotes();
    const t = setInterval(reloadNotes, POLL_MS);
    return () => clearInterval(t);
  }, [reloadNotes]);

  useEffect(() => {
    fetchProcedures(token).then(setProcedures).catch((e) => setLoadError(e.message));
    reloadOperations().catch((e) => setLoadError(e.message));
    // Operation statuses change when cycles run or autoclaves fail elsewhere.
    const t = setInterval(() => reloadOperations().catch(() => {}), POLL_MS);
    return () => clearInterval(t);
  }, [token, reloadOperations]);

  // Re-read the selected operation whenever the list changes so its batches stay current.
  useEffect(() => {
    if (selectedId == null) return;
    fetchOperationDetail(token, selectedId).then(setSelectedDetail).catch(() => setSelectedDetail(null));
  }, [selectedId, token, operations]);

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

  const unread = notes.filter((n) => !n.acknowledged_at).length;
  const selectedProcedure = procedures.find((p) => String(p.procedure_id) === String(procedureId));
  // Only show results that belong to the current selection; stale ones are ignored.
  const detail = selectedDetail?.operation.operation_id === selectedId ? selectedDetail : null;
  const reqItems = requirements?.procedureId === procedureId ? requirements.items : null;

  async function handleSubmit(e) {
    e.preventDefault();
    setResult(null);
    setSubmitting(true);
    try {
      const isoStart = new Date(scheduledStart).toISOString();
      const res = await registerOperation(token, Number(procedureId), isoStart);
      await reloadOperations();
      reloadNotes();
      setSelectedId(res.operation.operation_id);
      const id = res.operation.operation_id;
      const n = res.batches.length;
      const batches = `${n} ${n === 1 ? "batch" : "batches"}`;
      if (res.planning_status === "planned" && res.operation.status === "AT_RISK") {
        setResult({
          tone: "warn",
          text: `Operation #${id} is planned across ${batches}, but sterile equipment can't be ready 30 minutes before it starts. It's marked at risk.`,
        });
      } else if (res.planning_status === "planned") {
        setResult({
          tone: "good",
          text: `Operation #${id} is planned across ${batches}. The sterilisation team has been notified.`,
        });
        setProcedureId("");
        setScheduledStart("");
      } else {
        setResult({ tone: "bad", text: `Operation #${id} was registered, but planning failed: ${res.message}` });
      }
    } catch (err) {
      setResult({ tone: "bad", text: err.message });
    } finally {
      setSubmitting(false);
    }
  }

  const tabs = [
    { id: "operations", label: "Operations" },
    { id: "simulation", label: "Sterilisation" },
    { id: "notifications", label: "Notifications", count: unread },
    { id: "events", label: "Event log" },
    { id: "assistant", label: "Ask the data" },
  ];

  return (
    <div className="app">
      <header className="topbar">
        <div className="topbar-inner">
          <div className="brand">
            <Logo />
            <span>Sterilink</span>
          </div>
          <Tabs tabs={tabs} value={tab} onChange={setTab} />
          <div className="account">
            <div className="account-name">
              <span>{username}</span>
              <span className="account-role">{ROLE_LABELS[role] || role}</span>
            </div>
            <button className="btn btn-ghost btn-sm" onClick={onLogout}>
              Sign out
            </button>
          </div>
        </div>
      </header>

      <main className="page" key={tab}>
        {tab === "simulation" && (
          <Simulation
            token={token}
            role={role}
            onChanged={() => {
              reloadNotes();
              reloadOperations().catch(() => {});
            }}
          />
        )}

        {tab === "notifications" && (
          <Notifications token={token} role={role} items={notes} onChanged={reloadNotes} />
        )}

        {tab === "events" && <EventLog token={token} />}

        {tab === "assistant" && <Assistant token={token} />}

        {tab === "operations" && (
          <div className="stack-lg enter">
            <PageHead
              title="Operations"
              sub="Every scheduled ENT operation and the sterilisation batches planned for it."
            />

            {loadError && <div className="notice notice-bad">{loadError}</div>}

            {canSchedule && (
              <section className="panel">
                <div className="panel-head">
                  <h2>Register an operation</h2>
                  <p className="muted">Sterilink plans its batches straight away, finishing 30 minutes before the start.</p>
                </div>
                <form onSubmit={handleSubmit} className="form-row">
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
                </form>

                {selectedProcedure && reqItems && (
                  <Requirements items={reqItems} procedure={selectedProcedure} />
                )}

                {result && (
                  <div className={`notice notice-${result.tone}`} role="status">
                    {result.text}
                  </div>
                )}
              </section>
            )}

            <div className={`ops-layout ${detail ? "has-detail" : ""}`}>
              <section className="panel flush">
                <div className="panel-head padded">
                  <h2>Scheduled operations</h2>
                  <span className="muted tabular">{operations.length} total</span>
                </div>
                <div className="table-wrap">
                  <table className="table">
                    <thead>
                      <tr>
                        <th className="num">#</th>
                        <th>Procedure</th>
                        <th>Starts</th>
                        <th>Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {operations.map((op) => (
                        <tr
                          key={op.operation_id}
                          className={`clickable ${op.operation_id === selectedId ? "selected" : ""}`}
                          onClick={() => setSelectedId(op.operation_id === selectedId ? null : op.operation_id)}
                        >
                          <td className="num mono">{op.operation_id}</td>
                          <td className="strong">{op.procedure_name}</td>
                          <td className="tabular">{fmtDateTime(op.scheduled_start)}</td>
                          <td>
                            <StatusBadge status={op.status} />
                          </td>
                        </tr>
                      ))}
                      {operations.length === 0 && (
                        <tr>
                          <td colSpan={4} className="empty">
                            No operations yet.{canSchedule ? " Register one above to get started." : ""}
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </section>

              {detail && <OperationDetail detail={detail} onClose={() => setSelectedId(null)} />}
            </div>
          </div>
        )}
      </main>
    </div>
  );
}

function Tabs({ tabs, value, onChange }) {
  const listRef = useRef(null);
  const [indicator, setIndicator] = useState(null);

  // Slide one indicator between tabs instead of toggling a border per tab.
  useEffect(() => {
    const measure = () => {
      const el = listRef.current?.querySelector(`[data-tab="${value}"]`);
      if (el) setIndicator({ left: el.offsetLeft, width: el.offsetWidth });
    };
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [value, tabs.length]);

  return (
    <nav className="tabs" ref={listRef} role="tablist">
      {tabs.map((t) => (
        <button
          key={t.id}
          data-tab={t.id}
          role="tab"
          aria-selected={value === t.id}
          className={`tab ${value === t.id ? "active" : ""}`}
          onClick={() => onChange(t.id)}
        >
          {t.label}
          {t.count > 0 && <span className="tab-count tabular">{t.count}</span>}
        </button>
      ))}
      {indicator && (
        <span
          className="tab-indicator"
          style={{ transform: `translateX(${indicator.left}px)`, width: indicator.width }}
        />
      )}
    </nav>
  );
}

function Requirements({ items, procedure }) {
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

function OperationDetail({ detail, onClose }) {
  const op = detail.operation;
  return (
    <section className="panel flush detail enter" aria-label={`Operation ${op.operation_id}`}>
      <div className="panel-head padded">
        <div>
          <span className="eyebrow mono">Operation #{op.operation_id}</span>
          <h2>{op.procedure_name}</h2>
          <p className="muted tabular">
            Starts {fmtDateTime(op.scheduled_start)} · <StatusBadge status={op.status} />
          </p>
        </div>
        <button className="btn btn-ghost btn-sm" onClick={onClose} aria-label="Close details">
          Close
        </button>
      </div>
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr>
              <th className="num">Batch</th>
              <th>Autoclave</th>
              <th>Cycle</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {detail.batches.map((b) => (
              <tr key={b.batch_id}>
                <td className="num mono">{b.batch_id}</td>
                <td>{b.autoclave_name}</td>
                <td className="tabular nowrap">
                  {fmtTime(b.start_time)} – {fmtTime(b.expected_end)}
                </td>
                <td>
                  <StatusBadge status={b.status} />
                </td>
              </tr>
            ))}
            {detail.batches.length === 0 && (
              <tr>
                <td colSpan={4} className="empty">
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
