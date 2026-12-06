const BASE_URL = (import.meta.env.VITE_API_URL || "http://127.0.0.1:8000").replace(/\/$/, "");

// The backend issues JWTs that expire (480 min by default). When a request
// comes back 401 the session is no longer usable, so let the app sign out.
let onUnauthorized = null;
export function setUnauthorizedHandler(fn) {
  onUnauthorized = fn;
}

function authHeaders(token) {
  return { Authorization: `Bearer ${token}` };
}

async function parseOrThrow(res, { authed = true } = {}) {
  if (!res.ok) {
    if (res.status === 401 && authed && onUnauthorized) onUnauthorized();
    let detail = res.statusText;
    try {
      const body = await res.json();
      if (typeof body.detail === "string") {
        detail = body.detail;
      } else if (Array.isArray(body.detail)) {
        // FastAPI/Pydantic validation errors: a list of {loc, msg, ...}.
        detail = body.detail
          .map((d) => (d.msg ? d.msg.replace(/^Value error, /, "") : JSON.stringify(d)))
          .join("; ");
      } else if (body.detail) {
        detail = JSON.stringify(body.detail);
      }
    } catch {
      // ignore - no JSON body
    }
    const error = new Error(detail);
    error.status = res.status;
    throw error;
  }
  // /simulation/replans/latest legitimately returns null before any replan.
  const text = await res.text();
  return text ? JSON.parse(text) : null;
}

export async function login(username, password) {
  const form = new URLSearchParams();
  form.set("username", username);
  form.set("password", password);
  const res = await fetch(`${BASE_URL}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: form,
  });
  return parseOrThrow(res, { authed: false });
}

export async function fetchProcedures(token) {
  const res = await fetch(`${BASE_URL}/procedures`, { headers: authHeaders(token) });
  return parseOrThrow(res);
}

export async function fetchProcedureRequirements(token, procedureId) {
  const res = await fetch(`${BASE_URL}/procedures/${procedureId}/requirements`, {
    headers: authHeaders(token),
  });
  return parseOrThrow(res);
}

// filters: { status: ["PLANNED", ...], dateFrom, dateTo, q, upcoming }
export async function fetchOperations(token, filters = {}) {
  const q = new URLSearchParams();
  if (filters.status?.length) q.set("status", filters.status.join(","));
  if (filters.dateFrom) q.set("date_from", filters.dateFrom);
  if (filters.dateTo) q.set("date_to", filters.dateTo);
  if (filters.q) q.set("q", filters.q);
  if (filters.upcoming) q.set("upcoming", "true");
  const qs = q.toString();
  const res = await fetch(`${BASE_URL}/operations${qs ? `?${qs}` : ""}`, { headers: authHeaders(token) });
  return parseOrThrow(res);
}

export async function registerOperation(token, procedureId, scheduledStart) {
  const res = await fetch(`${BASE_URL}/operations`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeaders(token) },
    body: JSON.stringify({ procedure_id: procedureId, scheduled_start: scheduledStart }),
  });
  return parseOrThrow(res);
}

export async function fetchOperationDetail(token, operationId) {
  const res = await fetch(`${BASE_URL}/operations/${operationId}`, { headers: authHeaders(token) });
  return parseOrThrow(res);
}

async function sendJson(method, token, path, body) {
  const res = await fetch(`${BASE_URL}${path}`, {
    method,
    headers: { "Content-Type": "application/json", ...authHeaders(token) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return parseOrThrow(res);
}

const postJson = (token, path, body) => sendJson("POST", token, path, body);

async function getJson(token, path) {
  const res = await fetch(`${BASE_URL}${path}`, { headers: authHeaders(token) });
  return parseOrThrow(res);
}

// --- Operation lifecycle (scheduler) and plan approval (staff) ---------------

export const approvePlan = (token, id) => postJson(token, `/operations/${id}/approve-plan`);
export const startOperation = (token, id) => postJson(token, `/operations/${id}/start`);
export const completeOperation = (token, id) => postJson(token, `/operations/${id}/complete`);
export const cancelOperation = (token, id) => postJson(token, `/operations/${id}/cancel`);

// --- Autoclaves and batches (sterilisation staff; admin reads) ---------------

export const fetchAutoclaves = (token, includeInactive = false) =>
  getJson(token, `/autoclaves${includeInactive ? "?include_inactive=true" : ""}`);
export const fetchLatestReplan = (token) => getJson(token, "/replans/latest");
export const reportFailure = (token, id) => postJson(token, `/autoclaves/${id}/report-failure`);
export const startMaintenance = (token, id) => postJson(token, `/autoclaves/${id}/maintenance`);
export const restoreMachine = (token, id) => postJson(token, `/autoclaves/${id}/restore`);
export const startBatch = (token, id) => postJson(token, `/batches/${id}/start`);
export const completeBatch = (token, id) => postJson(token, `/batches/${id}/complete`);
export const fetchBatchOptions = (token, id) => getJson(token, `/batches/${id}/options`);
export const reassignBatch = (token, id, autoclaveId, startTime) =>
  sendJson("PUT", token, `/batches/${id}/assignment`, { autoclave_id: autoclaveId, start_time: startTime || null });

// --- Notifications ----------------------------------------------------------

export const fetchNotifications = (token) => getJson(token, "/notifications?limit=100");
export const fetchUnreadCount = (token) => getJson(token, "/notifications/unread-count");
export const markNotificationRead = (token, id) => postJson(token, `/notifications/${id}/read`);
export const markAllNotificationsRead = (token) => postJson(token, "/notifications/read-all");

// Live notifications: a Server-Sent Events stream from the backend, read with
// fetch so the token travels in a header (EventSource cannot send one).
// Resolves when the server closes the stream; rejects on network errors.
export async function openNotificationStream(token, { onEvent, signal }) {
  const res = await fetch(`${BASE_URL}/notifications/stream`, {
    headers: { ...authHeaders(token), Accept: "text/event-stream" },
    cache: "no-store",
    signal,
  });
  if (!res.ok) await parseOrThrow(res);
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    let end;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      let event = "message";
      let data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data += line.slice(5).trim();
      }
      if (data) onEvent(event, JSON.parse(data));
    }
  }
}

// --- Per-user settings -------------------------------------------------------

export const fetchSettings = (token) => getJson(token, "/me/settings");
export const saveSettings = (token, changes) => sendJson("PUT", token, "/me/settings", changes);

// --- Audit trail (admin) -----------------------------------------------------

// filters: { eventType, entityType, actor, dateFrom, dateTo, q, limit }
export function fetchAudit(token, filters = {}) {
  const q = new URLSearchParams();
  const map = { eventType: "event_type", entityType: "entity_type", actor: "actor",
    dateFrom: "date_from", dateTo: "date_to", q: "q", limit: "limit" };
  for (const [k, v] of Object.entries(filters)) if (v) q.set(map[k], v);
  return getJson(token, `/audit?${q.toString()}`);
}

// --- Master data (admin) -----------------------------------------------------

export const fetchMaster = (token, kind) => getJson(token, `/admin/${kind}`);
export const createMaster = (token, kind, data) => postJson(token, `/admin/${kind}`, data);
export const updateMaster = (token, kind, id, data) => sendJson("PATCH", token, `/admin/${kind}/${id}`, data);
export const setMasterActive = (token, kind, id, active) =>
  postJson(token, `/admin/${kind}/${id}/${active ? "reactivate" : "deactivate"}`);

// --- AI assistant -----------------------------------------------------------

export const askAssistant = (token, question) =>
  postJson(token, "/assistant/query", { question });

// --- Shared Demo Mode clock (backend-controlled) -----------------------------

export const fetchClock = (token) => getJson(token, "/clock");
export const setClockSpeed = (token, speed) => sendJson("PUT", token, "/clock/speed", { speed });
export const resetClock = (token) => postJson(token, "/clock/reset");
