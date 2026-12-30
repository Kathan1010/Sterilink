import { useCallback, useEffect, useRef, useState } from "react";
import { fetchNotifications, fetchSettings, fetchUnreadCount, openNotificationStream } from "./api";
import Notifications from "./Notifications";
import Settings from "./Settings";
import Toasts from "./Toasts";
import { claimAlert, kindInfo, playAlertSound, showDesktopNotification, unlockAudio } from "./alerts";
import Operations from "./Operations";
import StaffOperations from "./StaffOperations";
import Autoclaves from "./Autoclaves";
import { AdminOperations, AdminAutoclaves } from "./Overview";
import EventLog from "./EventLog";
import Assistant from "./Assistant";
import MasterData from "./MasterData";
import { Logo } from "./ui";
import { ROLE_LABELS } from "./format";
import { SimClock, SimClockBanner } from "./SimClock";
import { useClockSync } from "./clock";

const DEFAULT_SETTINGS = { popups_enabled: true, sounds_enabled: true, desktop_enabled: false };
const MAX_TOASTS = 3;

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

export default function Dashboard({ session, onHome, onLogout }) {
  const { access_token: token, username, role } = session;
  const roleTabs = ROLE_TABS[role] || [];
  const hasNotifications = roleTabs.some((t) => t.id === "notifications");

  const [tab, setTab] = useState(roleTabs[0]?.id);
  useClockSync(token);
  const [notes, setNotes] = useState([]);
  const [unread, setUnread] = useState(0);
  const [toasts, setToasts] = useState([]);
  const [live, setLive] = useState(false);
  const [settings, setSettings] = useState(DEFAULT_SETTINGS);
  const settingsRef = useRef(DEFAULT_SETTINGS);
  const seen = useRef(new Set()); // notification ids already shown: no duplicates

  // The server's count is the truth; re-read it shortly after changes so a
  // slow response can never leave the badge behind.
  const unreadTimer = useRef(null);
  const refreshUnread = useCallback(() => {
    clearTimeout(unreadTimer.current);
    unreadTimer.current = setTimeout(() => {
      fetchUnreadCount(token)
        .then((r) => setUnread(r.unread))
        .catch(() => {});
    }, 250);
  }, [token]);

  const reloadNotes = useCallback(() => {
    if (!hasNotifications) return;
    fetchNotifications(token)
      .then((rows) => {
        rows.forEach((n) => seen.current.add(n.notification_id));
        // Keep anything that arrived live while this request was in flight.
        const newest = rows.reduce((m, n) => Math.max(m, n.notification_id), 0);
        setNotes((prev) => [...prev.filter((p) => p.notification_id > newest), ...rows]);
      })
      .catch(() => {});
    refreshUnread();
  }, [token, hasNotifications, refreshUnread]);

  // Preferences are stored per user on the server.
  useEffect(() => {
    if (!hasNotifications) return;
    fetchSettings(token)
      .then((s) => {
        settingsRef.current = s;
        setSettings(s);
      })
      .catch(() => {});
  }, [token, hasNotifications]);

  const updateSettings = (s) => {
    settingsRef.current = s;
    setSettings(s);
  };

  // Sound needs a click or key press first (browser autoplay rules).
  useEffect(() => {
    if (!hasNotifications) return;
    const unlock = () => unlockAudio();
    window.addEventListener("pointerdown", unlock);
    window.addEventListener("keydown", unlock);
    return () => {
      window.removeEventListener("pointerdown", unlock);
      window.removeEventListener("keydown", unlock);
    };
  }, [hasNotifications]);

  const handleIncoming = useCallback(
    (n) => {
      if (seen.current.has(n.notification_id)) return;
      seen.current.add(n.notification_id);
      setNotes((prev) => [n, ...prev.filter((p) => p.notification_id !== n.notification_id)]);
      if (!n.read) setUnread((u) => u + 1);
      refreshUnread();

      const prefs = settingsRef.current;
      if (prefs.popups_enabled) {
        setToasts((prev) => [n, ...prev.filter((t) => t.notification_id !== n.notification_id)].slice(0, MAX_TOASTS));
      }
      // Sound and desktop alerts once per notification, even with several tabs.
      if (!claimAlert(username, n.notification_id)) return;
      if (prefs.sounds_enabled && kindInfo(n.kind).sound) playAlertSound();
      if (prefs.desktop_enabled && document.visibilityState !== "visible") showDesktopNotification(n);
    },
    [username, refreshUnread],
  );

  // Live notifications from the backend. The stream reconnects with back-off;
  // on every (re)connect the list is re-read so nothing missed is lost.
  useEffect(() => {
    if (!hasNotifications) return;
    const controller = new AbortController();
    let stopped = false;
    let attempt = 0;
    (async () => {
      while (!stopped) {
        try {
          await openNotificationStream(token, {
            signal: controller.signal,
            onEvent: (event, data) => {
              if (event === "ready") {
                attempt = 0;
                setLive(true);
                reloadNotes();
              } else if (event === "notification") {
                handleIncoming(data);
              }
            },
          });
        } catch (e) {
          if (stopped || e.name === "AbortError" || e.status === 401 || e.status === 403) return;
        }
        setLive(false);
        if (stopped) return;
        await new Promise((r) => setTimeout(r, Math.min(30000, 1000 * 2 ** attempt++)));
      }
    })();
    return () => {
      stopped = true;
      controller.abort();
    };
  }, [token, hasNotifications, reloadNotes, handleIncoming]);

  const dismissToast = (id) => setToasts((prev) => prev.filter((t) => t.notification_id !== id));
  const tabs = roleTabs.map((t) => (t.id === "notifications" ? { ...t, count: unread } : t));

  return (
    <div className="app">
      <header className="topbar">
        <div className="topbar-inner">
          <button type="button" className="brand brand-home" onClick={onHome} aria-label="Sterilink home">
            <Logo />
            <span>Sterilink</span>
          </button>
          <Tabs tabs={tabs} value={tab} onChange={setTab} />
          <SimClock token={token} />
          <div className="account">
            <div className="account-name">
              <span>{username}</span>
              <span className="account-role">{ROLE_LABELS[role] || role}</span>
            </div>
            {hasNotifications && (
              <button
                className={`btn btn-ghost btn-sm ${tab === "settings" ? "active" : ""}`}
                aria-pressed={tab === "settings"}
                onClick={() => setTab("settings")}
              >
                Settings
              </button>
            )}
            <button className="btn btn-ghost btn-sm" onClick={onLogout}>
              Sign out
            </button>
          </div>
        </div>
        <SimClockBanner token={token} />
      </header>

      <main className="page" key={tab}>
        {role === "ENT_SCHEDULER" && tab === "operations" && <Operations token={token} onChanged={reloadNotes} />}

        {role === "STERILISATION_STAFF" && tab === "scheduled" && (
          <StaffOperations token={token} onChanged={reloadNotes} />
        )}
        {role === "STERILISATION_STAFF" && tab === "autoclave" && (
          <Autoclaves token={token} onChanged={reloadNotes} onNavigate={setTab} />
        )}

        {tab === "notifications" && hasNotifications && (
          <Notifications token={token} role={role} items={notes} unread={unread} live={live} onChanged={reloadNotes} />
        )}
        {tab === "settings" && hasNotifications && (
          <Settings token={token} settings={settings} onSaved={updateSettings} />
        )}

        {role === "ADMIN" && tab === "operations" && <AdminOperations token={token} />}
        {role === "ADMIN" && tab === "autoclaves" && <AdminAutoclaves token={token} />}
        {role === "ADMIN" && tab === "events" && <EventLog token={token} />}
        {role === "ADMIN" && tab === "assistant" && <Assistant token={token} />}
        {role === "ADMIN" && tab === "master" && <MasterData token={token} />}
      </main>

      {hasNotifications && (
        <Toasts items={toasts} onDismiss={dismissToast} onOpen={() => setTab("notifications")} />
      )}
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
      // No tab is underlined while a page outside the tabs (Settings) is open.
      setIndicator(el ? { left: el.offsetLeft, width: el.offsetWidth } : null);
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
