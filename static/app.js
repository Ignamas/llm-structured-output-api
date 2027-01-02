const note = document.querySelector("#note");
const extractBtn = document.querySelector("#extract");
const statusEl = document.querySelector("#status");
const healthEl = document.querySelector("#health");
const emptyEl = document.querySelector("#empty");
const briefEl = document.querySelector("#brief");
const rawEl = document.querySelector("#raw-json");
const priorityEl = document.querySelector("#priority");
const accessForm = document.querySelector("#access");
const accessInput = document.querySelector("#api-key");
const accessSubmit = document.querySelector("#access-submit");
const accessStatus = document.querySelector("#access-status");
const workspaceEl = document.querySelector("#workspace");
const observabilityEl = document.querySelector("#observability");

const KEY_STORAGE = "brief-api-key";
let apiKey = sessionStorage.getItem(KEY_STORAGE) || "";
// En modo público el servidor entrega la página con el formulario de acceso visible.
const publicMode = !accessForm.hidden;
const POLL_MS = 2500;

const PRIORITY = {
  low: "Prioridad baja",
  medium: "Prioridad media",
  high: "Prioridad alta",
  critical: "Prioridad crítica",
};

const KIND = {
  functional: "funcional",
  non_functional: "no funcional",
  constraint: "restricción",
};

function setStatus(text) {
  statusEl.textContent = text;
}

function apiFetch(url, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (apiKey) headers["X-API-Key"] = apiKey;
  return fetch(url, { ...options, headers });
}

function showAccess(message = "") {
  accessForm.hidden = false;
  workspaceEl.hidden = true;
  observabilityEl.hidden = true;
  accessStatus.textContent = message;
  accessInput.focus();
}

function showWorkspace() {
  accessForm.hidden = true;
  workspaceEl.hidden = false;
  observabilityEl.hidden = false;
  accessStatus.textContent = "";
  accessInput.value = "";
}

function isAuthError(response) {
  return response.status === 401;
}

function forgetKey() {
  apiKey = "";
  sessionStorage.removeItem(KEY_STORAGE);
}

async function loadHealth() {
  try {
    const response = await fetch("/health");
    const body = await response.json();
    const report = body.model || body.ollama;
    if (report?.reachable) {
      const host = report.hosts.find((item) => item.reachable);
      const backend = host.backend === "openai" ? "ik_llama.cpp" : host.backend || "modelo";
      healthEl.dataset.state = "ok";
      healthEl.textContent = `${backend} disponible en ${host.host}`;
    } else {
      healthEl.dataset.state = "bad";
      healthEl.textContent = "El modelo no responde";
    }
  } catch {
    healthEl.dataset.state = "bad";
    healthEl.textContent = "No se pudo leer el estado";
  }
}

async function loadExample(name) {
  const response = await apiFetch(`/v1/examples/${name}`);
  const body = await response.json();
  if (isAuthError(response)) {
    forgetKey();
    showAccess(body.message);
    return;
  }
  note.value = body.text.trim();
  note.focus();
}

function renderBrief(payload) {
  const data = payload.data;
  const meta = payload.meta;
  emptyEl.hidden = true;
  briefEl.hidden = false;
  priorityEl.hidden = false;
  priorityEl.textContent = PRIORITY[data.priority] || data.priority;
  document.querySelector("#brief-title").textContent = data.title;
  document.querySelector("#brief-summary").textContent = data.summary;
  document.querySelector("#brief-meta").innerHTML = [
    ["Request", meta.request_id],
    ["Modelo", `${meta.model} · ${meta.host}`],
    ["Intentos", String(meta.attempts)],
    ["Latencia", `${meta.latency_ms} ms`],
    ["Tokens", `${meta.prompt_tokens} entrada / ${meta.completion_tokens} salida`],
    ["Confianza", String(data.confidence)],
    ["Sistemas", data.systems.join(", ") || "No mencionados"],
  ]
    .map(([label, value]) => `<div><dt>${label}</dt><dd>${escapeHtml(value)}</dd></div>`)
    .join("");

  document.querySelector("#requirements").innerHTML = data.requirements
    .map((item) => `<li><strong>${escapeHtml(item.id)}</strong> · ${escapeHtml(KIND[item.kind] || item.kind)}. ${escapeHtml(item.statement)}</li>`)
    .join("");
  document.querySelector("#risks").innerHTML = data.risks.length
    ? data.risks.map((item) => `<li>${escapeHtml(item.statement)} <em>(${escapeHtml(PRIORITY[item.severity] || item.severity)})</em></li>`).join("")
    : "<li>Sin riesgos explícitos en la nota.</li>";
  document.querySelector("#questions").innerHTML = data.open_questions.length
    ? data.open_questions.map((item) => `<li>${escapeHtml(item)}</li>`).join("")
    : "<li>La nota no dejó preguntas abiertas.</li>";
  rawEl.textContent = JSON.stringify(payload, null, 2);
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

async function refreshObservability() {
  const [metricsResponse, tracesResponse] = await Promise.all([apiFetch("/metrics"), apiFetch("/v1/traces")]);
  const metrics = await metricsResponse.json();
  const traces = await tracesResponse.json();
  if (!metricsResponse.ok || !tracesResponse.ok) {
    return metrics.message || traces.message || "No se pudieron leer las métricas.";
  }
  const grid = document.querySelector("#metric-grid");
  const cells = [
    ["Pedidos", metrics.requests_total],
    ["Éxitos", metrics.success_total],
    ["Fallos", metrics.failure_total],
    ["Reintentos", metrics.retries_total],
    ["Validación fallida", metrics.validation_failures_total],
    ["p50", metrics.latency_ms_p50 == null ? "—" : `${metrics.latency_ms_p50} ms`],
    ["p95", metrics.latency_ms_p95 == null ? "—" : `${metrics.latency_ms_p95} ms`],
    ["Tokens", `${metrics.prompt_tokens_total} / ${metrics.completion_tokens_total}`],
  ];
  grid.innerHTML = cells.map(([label, value]) => `<div><dt>${label}</dt><dd>${value}</dd></div>`).join("");

  const body = document.querySelector("#traces");
  if (!traces.items.length) {
    body.innerHTML = `<tr><td colspan="6">Sin pedidos todavía.</td></tr>`;
    return null;
  }
  body.innerHTML = traces.items
    .map((item) => {
      const result = item.ok ? `<span class="ok">Aceptado</span>` : `<span class="bad">Rechazado</span>`;
      const tokens = item.ok ? `${item.prompt_tokens}/${item.completion_tokens}` : "—";
      const detail = item.ok ? item.title || item.model : item.error;
      return `<tr>
        <td>${escapeHtml(item.request_id)}</td>
        <td>${result}</td>
        <td>${item.attempts}</td>
        <td>${item.latency_ms} ms</td>
        <td>${tokens}</td>
        <td>${escapeHtml(detail || "")}</td>
      </tr>`;
    })
    .join("");
  return null;
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function readJson(response) {
  if (response.status === 524) {
    return { ok: false, status: 524, payload: { message: "La conexión se cortó porque el modelo tardó demasiado. Probá de nuevo." } };
  }
  return { ok: response.ok, status: response.status, payload: await response.json() };
}

async function requestBrief(text) {
  const options = {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
  };
  if (!publicMode) return readJson(await apiFetch("/v1/briefs", options));

  // En modo público se usa un trabajo en segundo plano para tolerar respuestas largas.
  const created = await readJson(await apiFetch("/v1/jobs", options));
  if (!created.ok) return created;
  let failures = 0;
  while (true) {
    await sleep(POLL_MS);
    let polled;
    try {
      polled = await readJson(await apiFetch(`/v1/jobs/${created.payload.job_id}`));
    } catch (error) {
      if (++failures > 5) throw error;
      continue;
    }
    if (!polled.ok) return polled;
    failures = 0;
    const job = polled.payload;
    if (job.status === "done") {
      return { ok: job.status_code < 400, status: job.status_code, payload: job.result };
    }
    setStatus(`Consultando el modelo y validando el schema… ${job.elapsed_seconds} s`);
  }
}

extractBtn.addEventListener("click", async () => {
  const text = note.value.trim();
  if (text.length < 20) {
    setStatus("La nota necesita al menos 20 caracteres.");
    note.focus();
    return;
  }
  extractBtn.disabled = true;
  setStatus("Consultando el modelo y validando el schema…");
  try {
    const response = await requestBrief(text);
    const payload = response.payload;
    if (isAuthError(response)) {
      forgetKey();
      setStatus("");
      showAccess(payload.message);
      return;
    }
    rawEl.textContent = JSON.stringify(payload, null, 2);
    if (!response.ok) {
      briefEl.hidden = true;
      emptyEl.hidden = false;
      priorityEl.hidden = true;
      const last = Array.isArray(payload.attempts) ? payload.attempts.at(-1) : null;
      const detail = last?.detail ? ` Último intento: ${last.detail}` : "";
      setStatus((payload.message || "La API rechazó la respuesta del modelo.") + detail);
    } else {
      renderBrief(payload);
      setStatus(payload.meta.retried ? "El primer intento no cerró. El reintento sí pasó el schema." : "Brief aceptado en el primer intento.");
    }
  } catch {
    setStatus("No se pudo hablar con la API.");
  } finally {
    extractBtn.disabled = false;
    if (accessForm.hidden) await refreshObservability().catch(() => {});
  }
});

accessForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  apiKey = accessInput.value.trim();
  accessSubmit.disabled = true;
  accessStatus.textContent = "";
  try {
    const error = await refreshObservability();
    if (error) {
      forgetKey();
      showAccess(error);
    } else {
      sessionStorage.setItem(KEY_STORAGE, apiKey);
      showWorkspace();
    }
  } catch {
    forgetKey();
    showAccess("No se pudo validar la clave. Revisá que esté bien escrita.");
  } finally {
    accessSubmit.disabled = false;
  }
});

document.querySelectorAll("[data-example]").forEach((button) => {
  button.addEventListener("click", () => loadExample(button.dataset.example));
});

async function start() {
  const health = loadHealth();
  if (!publicMode) {
    forgetKey();
    await Promise.all([health, refreshObservability()]);
    return;
  }
  if (!apiKey) {
    showAccess();
    return;
  }
  const error = await refreshObservability().catch(() => "No se pudo validar la clave.");
  if (error) {
    forgetKey();
    showAccess(error);
  } else {
    showWorkspace();
  }
}

start();
