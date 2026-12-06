import { useCallback, useEffect, useRef, useState } from "react";
import { fetchNotifications } from "./api";
import Notifications from "./Notifications";
import Operations from "./Operations";
import StaffOperations from "./StaffOperations";
import Autoclaves from "./Autoclaves";
import { AdminOperations, AdminAutoclaves } from "./Overview";
import EventLog from "./EventLog";
import Assistant from "./Assistant";
import MasterData from "./MasterData";
import { Logo } from "./ui";
import { ROLE_LABELS } from "./format";

const POLL_MS = 10000;

// Each role sees only its own tabs; the backend enforces the same split.
const ROLE_TABS = {
  ENT_SCHEDULER: [
    { id: "operations", label: "Operations" },
    { id: "notifications", label: "Notifications" },
  ],
  STERILISATION_STAFF: [
    { id: "scheduled", label: "Operations Scheduled" },
    { id: "autoclave", label: "Autoclave" },
    { id: "notifications", label: "Notifications" },
  ],
  ADMIN: [
    { id: "operations", label: "Operations" },
    { id: "autoclaves", label: "Autoclaves" },
    { id: "events", label: "Event logs" },
    { id: "assistant", label: "Ask the data" },
    { id: "master", label: "Master data" },
  ],
};

export default function Dashboard({ session, onLogout }) {
  const { access_token: token, username, role } = session;
  const roleTabs = ROLE_TABS[role] || [];
  const hasNotifications = roleTabs.some((t) => t.id === "notifications");

  const [tab, setTab] = useState(roleTabs[0]?.id);
  const [notes, setNotes] = useState([]);

  const reloadNotes = useCallback(() => {
    if (!hasNotifications) return;
    fetchNotifications(token).then(setNotes).catch(() => {});
  }, [token, hasNotifications]);

  useEffect(() => {
    reloadNotes();
    const t = setInterval(reloadNotes, POLL_MS);
    return () => clearInterval(t);
  }, [reloadNotes]);

  const unread = notes.filter((n) => !n.acknowledged_at).length;
  const tabs = roleTabs.map((t) => (t.id === "notifications" ? { ...t, count: unread } : t));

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
        {role === "ENT_SCHEDULER" && tab === "operations" && <Operations token={token} onChanged={reloadNotes} />}

        {role === "STERILISATION_STAFF" && tab === "scheduled" && (
          <StaffOperations token={token} onChanged={reloadNotes} />
        )}
        {role === "STERILISATION_STAFF" && tab === "autoclave" && (
          <Autoclaves token={token} onChanged={reloadNotes} />
        )}

        {tab === "notifications" && hasNotifications && (
          <Notifications token={token} role={role} items={notes} onChanged={reloadNotes} />
        )}

        {role === "ADMIN" && tab === "operations" && <AdminOperations token={token} />}
        {role === "ADMIN" && tab === "autoclaves" && <AdminAutoclaves token={token} />}
        {role === "ADMIN" && tab === "events" && <EventLog token={token} />}
        {role === "ADMIN" && tab === "assistant" && <Assistant token={token} />}
        {role === "ADMIN" && tab === "master" && <MasterData token={token} />}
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
