import { useCallback, useEffect, useState } from "react";
import { createMaster, fetchMaster, setMasterActive, updateMaster } from "./api";
import StatusBadge from "./StatusBadge";
import { ROLE_LABELS, plural } from "./format";
import { PageHead } from "./ui";

const ROLE_OPTIONS = Object.entries(ROLE_LABELS);
const CATEGORY_OPTIONS = [
  ["INSTRUMENT", "Instrument"],
  ["LINEN", "Linen"],
];

// One entry per master-data type: how to list it and which fields to edit.
// Field options can depend on other lists (e.g. the active processes).
const SECTIONS = {
  users: {
    label: "Users",
    noun: "user",
    id: "user_id",
    name: (r) => r.username,
    columns: [
      ["Username", (r) => <span className="strong">{r.username}</span>],
      ["Name", (r) => r.name],
      ["Role", (r) => ROLE_LABELS[r.role] || r.role],
    ],
    fields: [
      { name: "username", label: "Username", type: "text" },
      { name: "name", label: "Full name", type: "text" },
      { name: "role", label: "Role", type: "select", options: () => ROLE_OPTIONS },
      { name: "password", label: "Password", type: "password", hint: "At least 8 characters", editHint: "Leave blank to keep" },
    ],
  },
  autoclaves: {
    label: "Autoclaves",
    noun: "autoclave",
    id: "autoclave_id",
    name: (r) => r.autoclave_name,
    columns: [
      ["Autoclave", (r) => <span className="strong">{r.autoclave_name}</span>],
      ["Process", (r) => r.process_name],
      ["Capacity", (r) => <span className="tabular">{r.capacity}</span>],
      ["Machine status", (r) => <StatusBadge status={r.status} />],
      ["Active cycles", (r) => <span className="tabular">{r.active_batches}</span>],
    ],
    fields: [
      { name: "autoclave_name", label: "Name", type: "text" },
      { name: "process_id", label: "Sterilisation process", type: "select", options: (l) => processOptions(l) },
      { name: "capacity", label: "Capacity (sets per cycle)", type: "number", min: 1 },
    ],
  },
  equipment: {
    label: "Equipment",
    noun: "equipment item",
    id: "equipment_id",
    name: (r) => r.equipment_name,
    columns: [
      ["Equipment", (r) => <span className="strong">{r.equipment_name}</span>],
      ["Category", (r) => (r.category === "LINEN" ? "Linen" : "Instrument")],
      ["Process", (r) => r.process_name],
      ["Quantity", (r) => <span className="tabular">{r.total_quantity}</span>],
      ["In active cycles", (r) => <span className="tabular">{r.in_active_batches}</span>],
    ],
    fields: [
      { name: "equipment_name", label: "Name", type: "text" },
      { name: "category", label: "Category", type: "select", options: () => CATEGORY_OPTIONS },
      { name: "process_id", label: "Sterilisation process", type: "select", options: (l) => processOptions(l) },
      { name: "total_quantity", label: "Quantity in stock", type: "number", min: 0 },
    ],
  },
  procedures: {
    label: "Procedures",
    noun: "procedure",
    id: "procedure_id",
    name: (r) => r.procedure_name,
    columns: [
      ["Procedure", (r) => <span className="strong">{r.procedure_name}</span>],
      ["Duration", (r) => <span className="tabular">{r.duration_min} min</span>],
      [
        "Equipment required",
        (r) =>
          r.requirements.length ? (
            r.requirements.map((q) => (
              <div key={q.equipment_id} className="tabular">
                {q.quantity}× {q.equipment_name} <span className="sub">· {q.process_name}</span>
              </div>
            ))
          ) : (
            <span className="text-warn">None (can't be planned)</span>
          ),
      ],
    ],
    fields: [
      { name: "procedure_name", label: "Name", type: "text" },
      { name: "duration_min", label: "Duration (min)", type: "number", min: 1 },
    ],
    requirements: true,
  },
  processes: {
    label: "Sterilisation processes",
    noun: "process",
    id: "process_id",
    name: (r) => r.process_name,
    columns: [
      ["Process", (r) => <span className="strong">{r.process_name}</span>],
      ["Temperature", (r) => <span className="tabular">{Number(r.temperature_c)}°C</span>],
      ["Cycle", (r) => <span className="tabular">{r.duration_min} min</span>],
      ["Used by", (r) => `${plural(r.autoclave_count, "autoclave", "autoclaves")}, ${plural(r.equipment_count, "item", "items")}`],
    ],
    fields: [
      { name: "process_name", label: "Name", type: "text" },
      { name: "temperature_c", label: "Temperature (°C)", type: "number", min: 1, step: "0.1" },
      { name: "duration_min", label: "Cycle duration (min)", type: "number", min: 1 },
    ],
  },
};

function processOptions(lookups) {
  return (lookups.processes || []).filter((p) => p.is_active).map((p) => [p.process_id, `${p.process_name} · ${p.duration_min} min`]);
}

// Admin: users, autoclaves, equipment, procedures and processes. Records are
// added, edited and deactivated; nothing referenced is ever deleted.
export default function MasterData({ token }) {
  const [kind, setKind] = useState("users");
  const [loaded, setLoaded] = useState({ kind: null, rows: [] });
  const [lookups, setLookups] = useState({});
  const [form, setForm] = useState(null); // { mode: "create" | "edit", row?, values, reqs }
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const section = SECTIONS[kind];
  // Rows belong to the section they were loaded for; ignore them while another loads.
  const rows = loaded.kind === kind ? loaded.rows : [];

  const load = useCallback(async () => {
    const [list, processes, equipment] = await Promise.all([
      fetchMaster(token, kind),
      fetchMaster(token, "processes"),
      fetchMaster(token, "equipment"),
    ]);
    setLoaded({ kind, rows: list });
    setLookups({ processes, equipment });
  }, [token, kind]);

  useEffect(() => {
    setForm(null);
    setError(null);
    setNotice(null);
    load().catch((e) => setError(e.message));
  }, [load]);

  function openCreate() {
    const values = Object.fromEntries(section.fields.map((f) => [f.name, ""]));
    setForm({ mode: "create", values, reqs: section.requirements ? [{ equipment_id: "", quantity: 1 }] : null });
    setError(null);
    setNotice(null);
  }

  function openEdit(row) {
    const values = Object.fromEntries(section.fields.map((f) => [f.name, f.type === "password" ? "" : row[f.name] ?? ""]));
    const reqs = section.requirements ? row.requirements.map((q) => ({ equipment_id: q.equipment_id, quantity: q.quantity })) : null;
    setForm({ mode: "edit", row, values, reqs });
    setError(null);
    setNotice(null);
  }

  function payload() {
    const out = {};
    for (const f of section.fields) {
      let v = form.values[f.name];
      if (f.type === "password" && !v) continue;
      if (f.type === "number" || (f.type === "select" && f.name.endsWith("_id"))) v = v === "" ? null : Number(v);
      out[f.name] = v;
    }
    if (form.reqs) {
      out.requirements = form.reqs
        .filter((q) => q.equipment_id !== "")
        .map((q) => ({ equipment_id: Number(q.equipment_id), quantity: Number(q.quantity) }));
    }
    return out;
  }

  async function submit(e) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      if (form.mode === "create") {
        await createMaster(token, kind, payload());
        setNotice(`${capital(section.noun)} added.`);
      } else {
        await updateMaster(token, kind, form.row[section.id], payload());
        setNotice(`${section.name(form.row)} updated.`);
      }
      setForm(null);
      await load();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function toggleActive(row) {
    const active = !row.is_active;
    const name = section.name(row);
    if (!active && !window.confirm(`Deactivate ${name}? It stays on record and can be reactivated later.`)) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await setMasterActive(token, kind, row[section.id], active);
      setNotice(`${name} ${active ? "reactivated" : "deactivated"}.`);
      await load();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack-lg enter">
      <PageHead
        title="Master data"
        sub="Users, machines, equipment, procedures and sterilisation processes. Changes are validated against live plans and recorded in the event log. Records are deactivated, never deleted."
      />

      <div className="segmented" role="tablist">
        {Object.entries(SECTIONS).map(([k, s]) => (
          <button key={k} role="tab" aria-pressed={k === kind} className="btn btn-secondary btn-sm" onClick={() => setKind(k)}>
            {s.label}
          </button>
        ))}
      </div>

      {form && (
        <section className="panel enter">
          <div className="panel-head">
            <h2>{form.mode === "create" ? `Add ${section.noun}` : `Edit ${section.name(form.row)}`}</h2>
            <button className="btn btn-ghost btn-sm" onClick={() => setForm(null)}>
              Close
            </button>
          </div>
          <form className="stack" onSubmit={submit}>
            <div className="form-grid">
              {section.fields.map((f) => (
                <Field
                  key={f.name}
                  field={f}
                  lookups={lookups}
                  editing={form.mode === "edit"}
                  value={form.values[f.name]}
                  onChange={(v) => setForm({ ...form, values: { ...form.values, [f.name]: v } })}
                />
              ))}
            </div>
            {form.reqs && (
              <RequirementsEditor
                equipment={lookups.equipment || []}
                rows={form.reqs}
                onChange={(reqs) => setForm({ ...form, reqs })}
              />
            )}
            {form.reqs && form.mode === "edit" && (
              <p className="sub">Requirement changes apply to operations scheduled from now on; existing plans keep their batches.</p>
            )}
            <div className="btn-row">
              <button type="submit" className="btn btn-primary" disabled={busy}>
                {busy ? "Saving…" : form.mode === "create" ? `Add ${section.noun}` : "Save changes"}
              </button>
            </div>
          </form>
        </section>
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

      <section className="panel flush">
        <div className="panel-head padded">
          <div>
            <h2>{section.label}</h2>
            <p className="muted tabular">
              {rows.filter((r) => r.is_active).length} active
              {rows.some((r) => !r.is_active) ? `, ${rows.filter((r) => !r.is_active).length} deactivated` : ""}
            </p>
          </div>
          {!form && (
            <button className="btn btn-primary btn-sm" onClick={openCreate}>
              Add {section.noun}
            </button>
          )}
        </div>
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                {section.columns.map(([label]) => (
                  <th key={label}>{label}</th>
                ))}
                <th>Record</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r[section.id]} className={r.is_active ? "" : "row-completed"}>
                  {section.columns.map(([label, render]) => (
                    <td key={label}>{render(r)}</td>
                  ))}
                  <td>{r.is_active ? <span className="status tone-good">Active</span> : <span className="status tone-neutral">Deactivated</span>}</td>
                  <td className="actions">
                    <div className="btn-row">
                      <button className="btn btn-secondary btn-sm" disabled={busy} onClick={() => openEdit(r)}>
                        Edit
                      </button>
                      <button className="btn btn-ghost btn-sm" disabled={busy} onClick={() => toggleActive(r)}>
                        {r.is_active ? "Deactivate" : "Reactivate"}
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
              {rows.length === 0 && (
                <tr>
                  <td colSpan={section.columns.length + 2} className="empty">
                    Nothing here yet.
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

function Field({ field, lookups, value, onChange, editing }) {
  const hint = editing ? field.editHint || field.hint : field.hint;
  return (
    <label className="field">
      <span>
        {field.label}
        {hint ? <span className="muted"> · {hint}</span> : null}
      </span>
      {field.type === "select" ? (
        <select value={value} onChange={(e) => onChange(e.target.value)} required>
          <option value="" disabled>
            Choose…
          </option>
          {field.options(lookups).map(([v, l]) => (
            <option key={v} value={v}>
              {l}
            </option>
          ))}
        </select>
      ) : (
        <input
          type={field.type}
          value={value}
          min={field.min}
          step={field.step}
          required={!(field.type === "password" && editing)}
          autoComplete={field.type === "password" ? "new-password" : "off"}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
    </label>
  );
}

function RequirementsEditor({ equipment, rows, onChange }) {
  const active = equipment.filter((e) => e.is_active);
  const set = (i, patch) => onChange(rows.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  return (
    <div className="stack">
      <span className="eyebrow">Equipment required per operation</span>
      {rows.map((r, i) => (
        <div key={i} className="req-editor">
          <label className="field">
            <span>Equipment</span>
            <select value={r.equipment_id} onChange={(e) => set(i, { equipment_id: e.target.value })} required>
              <option value="" disabled>
                Choose…
              </option>
              {active.map((e) => (
                <option
                  key={e.equipment_id}
                  value={e.equipment_id}
                  disabled={rows.some((x, j) => j !== i && String(x.equipment_id) === String(e.equipment_id))}
                >
                  {e.equipment_name} · {e.process_name} · {e.total_quantity} in stock
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>Quantity</span>
            <input type="number" min={1} value={r.quantity} onChange={(e) => set(i, { quantity: e.target.value })} required />
          </label>
          <button type="button" className="btn btn-ghost btn-sm" disabled={rows.length === 1} onClick={() => onChange(rows.filter((_, j) => j !== i))}>
            Remove
          </button>
        </div>
      ))}
      <div>
        <button type="button" className="btn btn-secondary btn-sm" onClick={() => onChange([...rows, { equipment_id: "", quantity: 1 }])}>
          Add equipment
        </button>
      </div>
    </div>
  );
}

function capital(s) {
  return s.charAt(0).toUpperCase() + s.slice(1);
}
