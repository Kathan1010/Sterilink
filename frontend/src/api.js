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

export async function fetchOperations(token) {
  const res = await fetch(`${BASE_URL}/operations`, { headers: authHeaders(token) });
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

async function postJson(token, path, body) {
  const res = await fetch(`${BASE_URL}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeaders(token) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return parseOrThrow(res);
}

async function getJson(token, path) {
  const res = await fetch(`${BASE_URL}${path}`, { headers: authHeaders(token) });
  return parseOrThrow(res);
}

// --- Simulation -------------------------------------------------------------

export const fetchSimulationState = (token) => getJson(token, "/simulation/state");
export const fetchLatestReplan = (token) => getJson(token, "/simulation/replans/latest");
export const failAutoclave = (token, id) => postJson(token, `/simulation/autoclaves/${id}/fail`);
export const setAutoclaveStatus = (token, id, status) =>
  postJson(token, `/simulation/autoclaves/${id}/status`, { status });
export const startBatch = (token, id) => postJson(token, `/simulation/batches/${id}/start`);
export const completeBatch = (token, id) => postJson(token, `/simulation/batches/${id}/complete`);

// --- Notifications ----------------------------------------------------------

export const fetchNotifications = (token) => getJson(token, "/notifications");
export const acknowledgeNotification = (token, id) => postJson(token, `/notifications/${id}/ack`);

// --- Event log (MongoDB) ----------------------------------------------------

export function fetchEvents(token, { eventType, operationId, limit = 100 } = {}) {
  const q = new URLSearchParams();
  if (eventType) q.set("event_type", eventType);
  if (operationId) q.set("operation_id", operationId);
  if (limit) q.set("limit", limit);
  return getJson(token, `/events?${q.toString()}`);
}

// --- AI assistant -----------------------------------------------------------

export const askAssistant = (token, question) =>
  postJson(token, "/assistant/query", { question });
