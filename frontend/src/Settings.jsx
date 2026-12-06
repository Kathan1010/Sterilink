import { useState } from "react";
import { saveSettings } from "./api";
import { desktopPermission, desktopSupported, playTestSound, soundSupported } from "./alerts";
import { PageHead } from "./ui";

// Per-user alert preferences, saved on the server so they follow the person
// to other browsers and laptops.
export default function Settings({ token, settings, onSaved }) {
  const [busy, setBusy] = useState(null);
  const [message, setMessage] = useState(null); // { tone, text }
  const [permission, setPermission] = useState(desktopPermission());

  async function save(changes, done) {
    setBusy(Object.keys(changes)[0]);
    setMessage(null);
    try {
      const saved = await saveSettings(token, changes);
      onSaved(saved);
      if (done) setMessage({ tone: "good", text: done });
    } catch (e) {
      setMessage({ tone: "bad", text: `Couldn't save your setting: ${e.message}` });
    } finally {
      setBusy(null);
    }
  }

  async function toggleDesktop(on) {
    if (!on) return save({ desktop_enabled: false });
    if (!desktopSupported()) {
      setMessage({ tone: "bad", text: "This browser can't show desktop notifications." });
      return;
    }
    let p = Notification.permission;
    if (p === "default") {
      // Ask only now, because the person just switched this on.
      try {
        p = await Notification.requestPermission();
      } catch {
        p = Notification.permission;
      }
      setPermission(p);
    }
    if (p !== "granted") {
      setMessage({
        tone: "warn",
        text:
          "Desktop notifications are blocked for Sterilink in this browser. To use them, allow notifications " +
          "for this site in your browser's settings, then switch this on again.",
      });
      return;
    }
    save({ desktop_enabled: true }, "Desktop notifications are on.");
  }

  async function testSound() {
    setMessage(null);
    try {
      const played = await playTestSound();
      setMessage(
        played
          ? { tone: "good", text: "Did you hear it? If not, check your computer's volume." }
          : { tone: "bad", text: "This browser couldn't play the sound." },
      );
    } catch {
      setMessage({ tone: "bad", text: "This browser couldn't play the sound." });
    }
  }

  const desktopBlocked = settings.desktop_enabled && permission !== "granted";

  return (
    <div className="stack-lg enter">
      <PageHead title="Settings" sub="Choose how Sterilink lets you know about new notifications. Saved to your account." />

      {message && (
        <div className={`notice notice-${message.tone}`} role={message.tone === "bad" ? "alert" : "status"}>
          {message.text}
        </div>
      )}

      <section className="panel flush">
        <ul className="settings-list">
          <SettingRow
            title="Pop-up notifications"
            description="Show a short message in the corner of the screen when something new arrives."
            checked={settings.popups_enabled}
            disabled={busy !== null}
            onChange={(on) => save({ popups_enabled: on })}
          />
          <SettingRow
            title="Notification sounds"
            description="Play a short chime for important notifications. Browsers only allow sound after you've clicked or typed on the page."
            checked={settings.sounds_enabled}
            disabled={busy !== null}
            onChange={(on) => save({ sounds_enabled: on })}
          >
            <button className="btn btn-secondary btn-sm" onClick={testSound} disabled={!soundSupported()}>
              Test sound
            </button>
          </SettingRow>
          <SettingRow
            title="Desktop notifications"
            description="Show notifications from your computer when Sterilink is open in another tab or window."
            checked={settings.desktop_enabled}
            disabled={busy !== null || !desktopSupported()}
            onChange={toggleDesktop}
          >
            {!desktopSupported() && <span className="sub">Not available in this browser.</span>}
            {desktopBlocked && (
              <span className="sub text-warn">
                {permission === "denied"
                  ? "Blocked in this browser's settings."
                  : "Not allowed in this browser yet."}{" "}
                {permission === "default" && (
                  <button className="btn btn-ghost btn-sm" onClick={() => toggleDesktop(true)}>
                    Allow here
                  </button>
                )}
              </span>
            )}
          </SettingRow>
        </ul>
      </section>
    </div>
  );
}

function SettingRow({ title, description, checked, disabled, onChange, children }) {
  return (
    <li className="settings-row">
      <div>
        <div className="strong">{title}</div>
        <p className="sub">{description}</p>
        {children && <div className="settings-extra">{children}</div>}
      </div>
      <label className="switch">
        <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
        <span className="switch-track" aria-hidden="true" />
        <span className="visually-hidden">{title}</span>
      </label>
    </li>
  );
}
