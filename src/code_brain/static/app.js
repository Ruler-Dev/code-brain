"use strict";

const state = { csrfToken: "", limits: null };

const byId = (id) => document.getElementById(id);

function setStatus(id, message, kind = "") {
  const element = byId(id);
  element.textContent = message;
  element.className = `status-message${kind ? ` ${kind}` : ""}`;
}

function formatNumber(value) {
  return new Intl.NumberFormat().format(Number.isFinite(Number(value)) ? Number(value) : 0);
}

async function api(path, options = {}) {
  const response = await fetch(path, { cache: "no-store", credentials: "same-origin", ...options });
  let payload;
  try {
    payload = await response.json();
  } catch {
    throw new Error(`Server returned HTTP ${response.status}.`);
  }
  if (!response.ok || payload.ok !== true) {
    throw new Error(payload?.error?.message || `Request failed with HTTP ${response.status}.`);
  }
  return payload.data;
}

function clearChildren(element) {
  while (element.firstChild) element.removeChild(element.firstChild);
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = String(text);
  return node;
}

function renderStats(stats) {
  const languages = stats.languages;
  byId("stat-sources").textContent = formatNumber(stats.sources);
  byId("stat-files").textContent = formatNumber(stats.files);
  byId("stat-chunks").textContent = formatNumber(stats.chunks);
  byId("stat-languages").textContent = formatNumber(
    Array.isArray(languages) ? languages.length : Object.keys(languages || {}).length,
  );
}

function renderSources(sources) {
  const body = byId("sources-body");
  clearChildren(body);
  byId("sources-count").textContent = `${sources.length} source${sources.length === 1 ? "" : "s"}`;
  if (!sources.length) {
    const row = element("tr");
    const cell = element("td", "empty-cell", "No indexed sources yet.");
    cell.colSpan = 4;
    row.appendChild(cell);
    body.appendChild(row);
    return;
  }
  for (const source of sources) {
    const row = element("tr");
    row.appendChild(element("td", "", source.name || "Unnamed"));
    row.appendChild(element("td", "", source.kind || "path"));
    const revisionCell = element("td");
    revisionCell.appendChild(element("code", "", String(source.revision || "—").slice(0, 12)));
    row.appendChild(revisionCell);
    row.appendChild(element("td", "", source.updated_at || "—"));
    body.appendChild(row);
  }
}

function renderResults(hits) {
  const list = byId("query-results");
  clearChildren(list);
  for (const hit of hits) {
    const card = element("article", "result-card");
    const meta = element("div", "result-meta");
    meta.appendChild(element("strong", "", hit.citation));
    meta.appendChild(element("span", "", hit.language || "text"));
    meta.appendChild(element("span", "", hit.kind || "code"));
    if (hit.symbol) meta.appendChild(element("span", "", hit.symbol));
    if (hit.truncated) meta.appendChild(element("span", "", "bounded excerpt"));
    card.appendChild(meta);
    const pre = element("pre");
    pre.appendChild(element("code", "", hit.snippet || ""));
    card.appendChild(pre);
    list.appendChild(card);
  }
}

async function refreshOverview() {
  const [stats, sources] = await Promise.all([api("/api/stats"), api("/api/sources")]);
  renderStats(stats);
  renderSources(sources);
}

async function runQuery(event) {
  event.preventDefault();
  const button = event.submitter;
  if (button) button.disabled = true;
  setStatus("query-status", "Searching indexed evidence…");
  try {
    const params = new URLSearchParams();
    for (const field of ["q", "source", "language", "sector", "facet", "limit"]) {
      const value = event.currentTarget.elements[field].value.trim();
      if (value) params.set(field, value);
    }
    const hits = await api(`/api/query?${params.toString()}`);
    renderResults(hits);
    setStatus("query-status", hits.length ? `${hits.length} citable result${hits.length === 1 ? "" : "s"}.` : "No matching evidence found.", hits.length ? "success" : "");
  } catch (error) {
    renderResults([]);
    setStatus("query-status", error.message, "error");
  } finally {
    if (button) button.disabled = false;
  }
}

async function uploadFile(event) {
  event.preventDefault();
  const button = event.submitter;
  const file = byId("upload-file").files[0];
  if (!file) return;
  if (state.limits && file.size > state.limits.max_upload_bytes) {
    setStatus("upload-status", "The selected file exceeds the local upload limit.", "error");
    return;
  }
  if (button) button.disabled = true;
  setStatus("upload-status", "Indexing file…");
  const data = new FormData();
  data.append("file", file);
  const name = byId("upload-name").value.trim();
  if (name) data.append("name", name);
  try {
    const result = await api("/api/upload", {
      method: "POST",
      headers: { "X-Code-Brain-CSRF": state.csrfToken },
      body: data,
    });
    setStatus("upload-status", `Indexed ${result.filename}.`, "success");
    event.currentTarget.reset();
    byId("upload-file-label").textContent = "Choose a text or code file";
    await refreshOverview();
  } catch (error) {
    setStatus("upload-status", error.message, "error");
  } finally {
    if (button) button.disabled = false;
  }
}

async function ingestGit(event) {
  event.preventDefault();
  const button = event.submitter;
  if (button) button.disabled = true;
  setStatus("git-status", "Cloning in the sandboxed worker…");
  const request = {
    url: byId("git-url").value.trim(),
    destination: byId("git-destination").value.trim(),
    ref: byId("git-ref").value.trim(),
  };
  const name = byId("git-name").value.trim();
  if (name) request.name = name;
  try {
    await api("/api/ingest-git", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Code-Brain-CSRF": state.csrfToken },
      body: JSON.stringify(request),
    });
    setStatus("git-status", "Repository cloned and indexed.", "success");
    event.currentTarget.reset();
    byId("git-ref").value = "main";
    await refreshOverview();
  } catch (error) {
    setStatus("git-status", error.message, "error");
  } finally {
    if (button) button.disabled = false;
  }
}

async function initialize() {
  byId("query-form").addEventListener("submit", runQuery);
  byId("upload-form").addEventListener("submit", uploadFile);
  byId("git-form").addEventListener("submit", ingestGit);
  byId("refresh-button").addEventListener("click", () => refreshOverview().catch(() => {}));
  byId("upload-file").addEventListener("change", (event) => {
    byId("upload-file-label").textContent = event.currentTarget.files[0]?.name || "Choose a text or code file";
  });
  document.addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
      event.preventDefault();
      byId("query-input").focus();
    }
  });
  try {
    const session = await api("/api/session");
    state.csrfToken = session.csrf_token;
    state.limits = session.limits;
    byId("query-input").maxLength = session.limits.max_query_chars;
    await refreshOverview();
  } catch (error) {
    setStatus("query-status", `Local server unavailable: ${error.message}`, "error");
  }
}

initialize();
