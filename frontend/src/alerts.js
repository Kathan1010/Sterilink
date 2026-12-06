// Alerts for schedulers and sterilisation staff: what each notification kind
// is called, whether it is important enough for a sound, and the sound and
// desktop-notification helpers. Every alert comes from a real backend
// notification delivered over the live stream; nothing here invents events.

// label: shown in the notification centre and pop-ups.
// sound: play the chime (only for things that need attention now).
export const KINDS = {
  // Sterilisation staff
  STERILISATION_REQUEST: { label: "New plan to approve", tone: "info", sound: true },
  REVISED_PLAN: { label: "Plan changed", tone: "active", sound: true },
  MACHINE_FAILURE: { label: "Machine not working", tone: "bad", sound: true },
  MACHINE_RESTORED: { label: "Machine working again", tone: "good", sound: false },
  CYCLE_UPCOMING: { label: "Cycle starting soon", tone: "info", sound: true },
  CYCLE_DUE: { label: "Check finished cycle", tone: "warn", sound: true },
  // ENT scheduler
  OPERATION_READY: { label: "Equipment ready", tone: "good", sound: true },
  DELAY_ALERT: { label: "May be delayed", tone: "warn", sound: true },
  DELAY_CLEARED: { label: "Back on track", tone: "good", sound: false },
  // Older notifications only.
  PLAN_APPROVED: { label: "Plan approved", tone: "good", sound: false },
};

export const kindInfo = (kind) => KINDS[kind] || { label: "Update", tone: "neutral", sound: false };

// A short summary for a pop-up: the opening sentence(s), kept brief.
export function popupText(message) {
  const lines = String(message || "").split("\n").map((l) => l.trim()).filter(Boolean);
  // A message that opens with a list ("These cycles have changed:") ends with
  // the instruction, which is what a pop-up should say.
  let first = lines[0] || "";
  if (first.endsWith(":") && lines.length > 1) first = lines[lines.length - 1];
  first = first.replace(/\s+/g, " ");
  // Whole sentences only, up to about two lines of a pop-up.
  const sentences = first.split(/(?<=[.!?])\s+/);
  let text = "";
  for (const sentence of sentences) {
    if (text && (text + " " + sentence).length > 180) break;
    text = text ? `${text} ${sentence}` : sentence;
  }
  return text.length > 220 ? `${text.slice(0, 217).trimEnd()}…` : text;
}

// --- Sound ------------------------------------------------------------------
// Browsers block audio until the person interacts with the page, so the
// AudioContext is only resumed from a click or key press (unlockAudio). Until
// then alerts stay silent rather than failing.

let audio = null;
let lastChimeAt = 0;
const CHIME_GAP_MS = 2000; // several notifications at once make one sound

function context() {
  if (!audio) {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return null;
    audio = new Ctx();
  }
  return audio;
}

export function unlockAudio() {
  const ctx = context();
  if (ctx && ctx.state === "suspended") ctx.resume().catch(() => {});
}

export const soundSupported = () => Boolean(window.AudioContext || window.webkitAudioContext);
export const soundReady = () => Boolean(audio && audio.state === "running");

function chime(ctx) {
  // Two soft rising notes (E5, A5), about half a second in all.
  const now = ctx.currentTime;
  [
    [659.25, 0],
    [880, 0.16],
  ].forEach(([freq, at]) => {
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.value = freq;
    gain.gain.setValueAtTime(0, now + at);
    gain.gain.linearRampToValueAtTime(0.16, now + at + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + at + 0.38);
    osc.connect(gain).connect(ctx.destination);
    osc.start(now + at);
    osc.stop(now + at + 0.4);
  });
}

// For an incoming notification: plays only if the page already has sound
// permission and no chime played in the last couple of seconds.
export function playAlertSound() {
  if (!soundReady()) return false;
  const t = Date.now();
  if (t - lastChimeAt < CHIME_GAP_MS) return false;
  lastChimeAt = t;
  chime(audio);
  return true;
}

// For the Settings "Test sound" button, which is itself a user interaction.
export async function playTestSound() {
  const ctx = context();
  if (!ctx) return false;
  if (ctx.state !== "running") await ctx.resume();
  if (ctx.state !== "running") return false;
  lastChimeAt = Date.now();
  chime(ctx);
  return true;
}

// --- One alert per notification, even with several tabs open ----------------
// Notification ids only grow, so remembering the highest one alerted per user
// is enough to stop another tab repeating the same sound or desktop alert.

export function claimAlert(username, notificationId) {
  const key = `sterilink:last-alerted:${username}`;
  try {
    const last = Number(localStorage.getItem(key) || 0);
    if (notificationId <= last) return false;
    localStorage.setItem(key, String(notificationId));
  } catch {
    // Storage unavailable (private mode): fall back to alerting in this tab.
  }
  return true;
}

// --- Desktop notifications ---------------------------------------------------

export const desktopSupported = () => typeof window !== "undefined" && "Notification" in window;
export const desktopPermission = () => (desktopSupported() ? Notification.permission : "unsupported");

export function showDesktopNotification(n) {
  if (!desktopSupported() || Notification.permission !== "granted") return false;
  try {
    const note = new Notification(n.title, {
      body: popupText(n.message),
      tag: `sterilink-${n.notification_id}`, // the OS shows each one only once
    });
    note.onclick = () => {
      window.focus();
      note.close();
    };
    return true;
  } catch {
    return false;
  }
}
