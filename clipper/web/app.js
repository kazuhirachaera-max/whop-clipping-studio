/* Clipping Studio: Phase 1 front end (projects + resumable uploads). No libraries. */
"use strict";

// Must match clipper/__init__.py (a test checks this).
const APP_VERSION = "0.3.0-dev.5";
const RESTART_HELP = "In the Codespaces terminal press Ctrl+C, then run: bash scripts/start.sh";

const app = document.getElementById("app");
const CONTENT_TYPES = {
  gaming: "Gaming", gta6: "GTA 6", podcast: "Podcast",
  interview: "Interview", business: "Business", general: "General",
};
const VIDEO_ACCEPT = "video/mp4,video/quicktime,video/x-m4v,.mp4,.mov,.m4v";
const BRIEF_ACCEPT = "application/pdf,image/png,image/jpeg,image/heic,image/webp,text/plain,.pdf,.png,.jpg,.jpeg,.heic,.webp,.txt,.md";
const RETRY_DELAYS = [1, 2, 4, 8, 15, 30, 30, 30]; // seconds

// ------------------------------------------------------------------ helpers

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function fmtBytes(n) {
  if (n == null) return "–";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i >= 3 ? 2 : i === 0 ? 0 : 1)} ${u[i]}`;
}

function fmtDuration(sec) {
  if (sec == null || !isFinite(sec)) return "unknown length";
  sec = Math.round(sec);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const mm = String(m).padStart(h ? 2 : 1, "0"), ss = String(s).padStart(2, "0");
  return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

function fmtEta(sec) {
  if (!isFinite(sec) || sec <= 0) return "";
  if (sec < 60) return `${Math.ceil(sec)}s left`;
  if (sec < 3600) return `${Math.ceil(sec / 60)} min left`;
  return `${(sec / 3600).toFixed(1)} h left`;
}

function fmtDate(ts) {
  return new Date(ts * 1000).toLocaleString(undefined, {
    month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
  });
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

let toastTimer;
function toast(msg, isError = false) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.className = "toast" + (isError ? " err" : "");
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, isError ? 6000 : 3000);
}

function showOutdatedBanner(serverVersion) {
  const el = document.getElementById("banner");
  el.innerHTML = `<strong>Restart needed.</strong> This page is version ${esc(APP_VERSION)}, but the server is
    still running ${esc(serverVersion || "an older version")}. ${esc(RESTART_HELP)}, then reload this page.`;
  el.hidden = false;
}

async function checkServerVersion() {
  try {
    const h = await api("GET", "/api/health");
    if (h.version !== APP_VERSION) showOutdatedBanner(h.version);
  } catch { /* connection problems are shown elsewhere */ }
}

// Screens load their data asynchronously. If the user switches screens before a slow load
// finishes, the old screen must not draw over the new one.
function stale(hashAtStart) { return location.hash !== hashAtStart; }

function setConn(ok) {
  const el = document.getElementById("conn");
  el.className = "conn " + (ok ? "ok" : "bad");
  el.title = ok ? "Connected to server" : "Can't reach server";
}

class ApiError extends Error {
  constructor(status, data) {
    super((data && data.error) || `Request failed (${status})`);
    this.status = status;
    this.data = data || {};
  }
}

async function api(method, path, body) {
  const opts = { method, headers: {}, credentials: "same-origin" };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch (e) {
    setConn(false);
    throw new ApiError(0, { error: "Can't reach the server. Is the Codespace running?" });
  }
  setConn(true);
  let data = null;
  const text = await res.text();
  try { data = text ? JSON.parse(text) : null; } catch { data = null; }
  if (!res.ok) {
    if (data === null && (res.status === 401 || res.status === 403 || res.redirected)) {
      throw new ApiError(res.status, { error: "Not signed in. Reload the page and sign in to GitHub." });
    }
    if (data === null) {
      throw new ApiError(res.status, { error: `The server didn't answer properly (HTTP ${res.status}). Check the Codespace is running, then try again.` });
    }
    if (res.status === 404 && (data.code === "unknown_route" || data.error === "Not found.")) {
      // The page is newer than the running server (code pulled, server not restarted).
      showOutdatedBanner(data.server_version);
      throw new ApiError(res.status, { ...data, error: `The server is running an older version of Clipping Studio, so it can't do this yet. ${RESTART_HELP}` });
    }
    throw new ApiError(res.status, data);
  }
  if (data === null && text) {
    // An HTML page instead of JSON usually means the Codespaces sign-in page.
    throw new ApiError(res.status, { error: "Unexpected response. Reload the page (you may need to sign in to GitHub again)." });
  }
  return data;
}

// Read a video's length in the browser, so we don't need FFmpeg for Phase 1.
function readDuration(file) {
  return new Promise((resolve) => {
    const v = document.createElement("video");
    const url = URL.createObjectURL(file);
    let done = false;
    const finish = (val) => {
      if (done) return;
      done = true;
      v.removeAttribute("src");
      v.load();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      resolve(val);
    };
    v.preload = "metadata";
    v.muted = true;
    v.playsInline = true;
    v.onloadedmetadata = () => finish(isFinite(v.duration) ? v.duration : null);
    v.onerror = () => finish(null);
    setTimeout(() => finish(null), 8000);
    v.src = url;
  });
}

// ------------------------------------------------------------ upload engine

const uploads = new Map(); // key: `${projectId}:${kind}` -> Uploader
let wakeLock = null;

async function holdWakeLock() {
  try {
    if ("wakeLock" in navigator && !wakeLock) {
      wakeLock = await navigator.wakeLock.request("screen");
      wakeLock.addEventListener("release", () => { wakeLock = null; });
    }
  } catch { /* not supported or denied; uploads still work */ }
}

function releaseWakeLockIfIdle() {
  const busy = [...uploads.values()].some((u) => u.state === "uploading" || u.state === "waiting");
  if (!busy && wakeLock) { wakeLock.release().catch(() => {}); wakeLock = null; }
}

class Uploader {
  constructor(projectId, kind, file, durationSeconds) {
    this.projectId = projectId;
    this.kind = kind;
    this.file = file;
    this.duration = durationSeconds;
    this.key = `${projectId}:${kind}`;
    this.storeKey = `clipper-upload:${projectId}:${kind}:${file.name}:${file.size}:${file.lastModified}`;
    this.offset = 0;
    this.state = "idle"; // idle | uploading | waiting | paused | done | error
    this.message = "";
    this.samples = [];   // [time, offset] for speed
    this.abort = null;
    this.stopRequested = false;
  }

  get percent() { return this.file.size ? (this.offset / this.file.size) * 100 : 0; }

  get speed() { // bytes per second over the last ~20 seconds
    const s = this.samples;
    if (s.length < 2) return 0;
    const [t0, o0] = s[0], [t1, o1] = s[s.length - 1];
    return t1 > t0 ? (o1 - o0) / ((t1 - t0) / 1000) : 0;
  }

  sample() {
    const now = Date.now();
    this.samples.push([now, this.offset]);
    while (this.samples.length > 2 && now - this.samples[0][0] > 20000) this.samples.shift();
  }

  update(state, message = "") {
    this.state = state;
    this.message = message;
    renderUploadState(this);
  }

  async start() {
    if (this.state === "uploading" || this.state === "waiting") return;
    this.stopRequested = false;
    holdWakeLock();
    this.update("uploading", "Preparing…");
    try {
      await this.ensureSession();
      await this.loop();
    } catch (e) {
      if (this.stopRequested) return;
      this.update("error", e.message || "Upload failed.");
    } finally {
      releaseWakeLockIfIdle();
    }
  }

  async ensureSession() {
    let id = null;
    try { id = localStorage.getItem(this.storeKey); } catch { /* private mode */ }
    if (id) {
      try {
        const st = await api("GET", `/api/uploads/${id}`);
        if (st.project_id === this.projectId && st.size === this.file.size) {
          this.uploadId = id;
          this.offset = st.offset;
          this.chunk = st.chunk_bytes;
          if (st.offset > 0) toast(`Resuming upload from ${Math.floor(this.percent)}%`);
          return;
        }
      } catch (e) {
        if (e.status === 0) throw e; // offline: don't start a fresh upload
      }
    }
    const st = await api("POST", `/api/projects/${this.projectId}/uploads`, {
      kind: this.kind, filename: this.file.name, size: this.file.size,
      duration_seconds: this.duration, permission_confirmed: this.kind === "video",
    });
    this.uploadId = st.upload_id;
    this.offset = st.offset;
    this.chunk = st.chunk_bytes;
    try { localStorage.setItem(this.storeKey, this.uploadId); } catch { /* ignore */ }
  }

  async loop() {
    let attempt = 0;
    this.samples = [];
    this.sample();
    while (this.offset < this.file.size) {
      if (this.stopRequested) return;
      const end = Math.min(this.offset + this.chunk, this.file.size);
      const blob = this.file.slice(this.offset, end);
      this.update("uploading");
      try {
        this.abort = new AbortController();
        const res = await fetch(`/api/uploads/${this.uploadId}?offset=${this.offset}`, {
          method: "PUT", body: blob, signal: this.abort.signal, credentials: "same-origin",
          headers: { "Content-Type": "application/octet-stream" },
        });
        setConn(true);
        let data = null;
        try { data = await res.json(); } catch { data = null; }
        if (res.status === 409 && data && typeof data.offset === "number") {
          this.offset = data.offset; // server tells us where it actually is
          continue;
        }
        if (res.status === 400 && data && typeof data.offset === "number") {
          this.offset = data.offset; // chunk was cut off; resend it
          throw new Error("Chunk was cut off");
        }
        if (res.status === 404) {
          this.forget();
          throw Object.assign(new Error("This upload expired on the server. Choose the file again."), { fatal: true });
        }
        if (!res.ok) {
          const msg = (data && data.error) || `Server error ${res.status}`;
          if (res.status < 500 || res.status === 507) throw Object.assign(new Error(msg), { fatal: true });
          throw new Error(msg);
        }
        if (data === null) {
          throw Object.assign(new Error("Not signed in. Reload the page and sign in to GitHub, then choose the file again to resume."), { fatal: true });
        }
        this.offset = data.offset;
        this.sample();
        attempt = 0;
        if (data.complete) {
          this.forget();
          this.update("done", "Upload complete");
          onUploadComplete(this, data.project);
          return;
        }
      } catch (e) {
        if (this.stopRequested) return;
        if (e.fatal) throw e;
        if (e.name !== "AbortError") setConn(false);
        if (attempt >= RETRY_DELAYS.length) {
          this.update("paused", "Connection keeps dropping. Tap Resume to try again.");
          return;
        }
        const wait = RETRY_DELAYS[attempt++];
        for (let s = wait; s > 0; s--) {
          if (this.stopRequested) return;
          if (this.retryNow) { this.retryNow = false; break; }
          this.update("waiting", `Connection lost. Retrying in ${s}s…`);
          await sleep(1000);
        }
      }
    }
  }

  pause() {
    this.stopRequested = true;
    if (this.abort) this.abort.abort();
    this.update("paused", "Paused. Tap Resume to continue.");
    releaseWakeLockIfIdle();
  }

  async cancel() {
    this.stopRequested = true;
    if (this.abort) this.abort.abort();
    if (this.uploadId) {
      try { await api("DELETE", `/api/uploads/${this.uploadId}`); } catch { /* ignore */ }
    }
    this.forget();
    uploads.delete(this.key);
    releaseWakeLockIfIdle();
    route();
  }

  forget() { try { localStorage.removeItem(this.storeKey); } catch { /* ignore */ } }
}

function onUploadComplete(up, project) {
  uploads.delete(up.key);
  toast(up.kind === "video" ? "Video uploaded ✓" : "Brief file uploaded ✓");
  if (location.hash === `#/p/${up.projectId}` && project) renderProject(project);
}

// Coming back to the tab (iPhone suspends background tabs): retry immediately.
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState !== "visible") return;
  for (const up of uploads.values()) {
    if (up.state === "waiting") up.retryNow = true;
    if (up.state === "uploading" || up.state === "waiting") holdWakeLock();
  }
});

window.addEventListener("beforeunload", (e) => {
  const busy = [...uploads.values()].some((u) => u.state === "uploading" || u.state === "waiting");
  if (busy) { e.preventDefault(); e.returnValue = ""; }
});

function uploadPanelHtml(up) {
  if (!up) return "";
  const p = Math.floor(up.percent);
  const controls = {
    uploading: `<button class="btn small" data-act="pause">Pause</button>`,
    waiting: `<button class="btn small" data-act="pause">Pause</button>`,
    paused: `<button class="btn small primary" data-act="resume">Resume</button>`,
    error: `<button class="btn small primary" data-act="resume">Try again</button>`,
    done: "",
    idle: "",
  }[up.state];
  return `
    <div class="upload-box" data-upload="${esc(up.key)}">
      <div class="row spread">
        <strong class="small" style="overflow-wrap:anywhere">${esc(up.file.name)}</strong>
        <span class="small muted" data-f="pct">${p}%</span>
      </div>
      <div class="meter${up.state === "waiting" || up.state === "paused" ? " warn" : ""}" style="margin-top:8px"
           role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${p}">
        <div data-f="bar" style="width:${up.percent}%"></div>
      </div>
      <div class="upload-stats">
        <span data-f="bytes">${fmtBytes(up.offset)} of ${fmtBytes(up.file.size)}</span>
        <span data-f="speed"></span>
      </div>
      <p class="small ${up.state === "error" ? "" : "muted"}" data-f="msg" style="margin:6px 0 0">${esc(up.message)}</p>
      <div class="row" style="margin-top:10px">
        ${controls}
        ${up.state !== "done" ? `<button class="btn small danger" data-act="cancel">Cancel</button>` : ""}
      </div>
      ${up.kind === "video" && up.state !== "done"
        ? `<p class="small muted" style="margin:10px 0 0">Keep this screen open. If Safari goes to the background the upload pauses, then resumes when you come back.</p>` : ""}
    </div>`;
}

function renderUploadState(up) {
  const box = document.querySelector(`[data-upload="${CSS.escape(up.key)}"]`);
  if (!box) return;
  const needsRebuild = box.dataset.state !== up.state;
  if (needsRebuild) {
    box.outerHTML = uploadPanelHtml(up);
    const fresh = document.querySelector(`[data-upload="${CSS.escape(up.key)}"]`);
    fresh.dataset.state = up.state;
    bindUploadButtons(fresh, up);
    return;
  }
  const p = up.percent;
  box.querySelector('[data-f="pct"]').textContent = `${Math.floor(p)}%`;
  box.querySelector('[data-f="bar"]').style.width = `${p}%`;
  box.querySelector(".meter").setAttribute("aria-valuenow", String(Math.floor(p)));
  box.querySelector('[data-f="bytes"]').textContent = `${fmtBytes(up.offset)} of ${fmtBytes(up.file.size)}`;
  const sp = up.speed;
  box.querySelector('[data-f="speed"]').textContent =
    sp > 0 ? `${fmtBytes(sp)}/s · ${fmtEta((up.file.size - up.offset) / sp)}` : "";
  box.querySelector('[data-f="msg"]').textContent = up.message;
}

function bindUploadButtons(box, up) {
  box.querySelectorAll("[data-act]").forEach((b) => {
    b.addEventListener("click", () => {
      const act = b.dataset.act;
      if (act === "pause") up.pause();
      if (act === "resume") up.start();
      if (act === "cancel" && confirm("Cancel this upload?")) up.cancel();
    });
  });
}

function mountUploads(root) {
  root.querySelectorAll("[data-upload]").forEach((box) => {
    const up = uploads.get(box.dataset.upload);
    if (up) { box.dataset.state = up.state; bindUploadButtons(box, up); renderUploadState(up); }
  });
}

async function beginUpload(projectId, kind, file) {
  const key = `${projectId}:${kind}`;
  const existing = uploads.get(key);
  if (existing && (existing.state === "uploading" || existing.state === "waiting")) {
    toast("An upload is already running here.", true);
    return;
  }
  let duration = null;
  if (kind === "video") {
    duration = await readDuration(file);
    if (duration && duration > 40 * 60) {
      if (!confirm(`This video is ${fmtDuration(duration)} long. The target is about 20 minutes, and longer videos take longer to process. Upload anyway?`)) return;
    }
  }
  const up = new Uploader(projectId, kind, file, duration);
  uploads.set(key, up);
  route(); // re-render so the progress panel appears
  up.start();
}

// ------------------------------------------------------------------- views

const FILTER_KEY = "clipper-project-filter";
function getProjectFilter() { try { return sessionStorage.getItem(FILTER_KEY) || "all"; } catch { return "all"; } }
function setProjectFilter(v) { try { sessionStorage.setItem(FILTER_KEY, v); } catch { /* ignore */ } }

async function renderList() {
  const here = location.hash;
  app.innerHTML = `<p class="muted center pad">Loading projects…</p>`;
  let data, storage;
  try {
    [data, storage] = await Promise.all([api("GET", "/api/projects"), api("GET", "/api/storage")]);
    if (stale(here)) return;
  } catch (e) {
    if (stale(here)) return;
    app.innerHTML = `<div class="notice err">${esc(e.message)}</div>
      <p style="margin-top:12px"><button class="btn" onclick="route()">Try again</button></p>`;
    return;
  }
  const all = data.projects;
  const campaigns = data.campaigns || [];
  let filter = getProjectFilter();
  if (filter !== "all" && filter !== "unassigned" && !campaigns.some((c) => c.id === filter)) filter = "all";
  const count = (f) => all.filter((p) => (f === "unassigned" ? !p.campaign_id : p.campaign_id === f)).length;
  const projects = filter === "all" ? all : all.filter((p) => (filter === "unassigned" ? !p.campaign_id : p.campaign_id === filter));
  const newHref = filter !== "all" && filter !== "unassigned" ? `#/new/${filter}` : "#/new";
  const usedPct = storage.disk_total ? (1 - storage.disk_free / storage.disk_total) * 100 : 0;
  const lowSpace = storage.disk_free < 3 * 1024 ** 3;
  const chip = (value, label, n) => `<button type="button" class="fchip" data-filter="${esc(value)}" aria-pressed="${filter === value}">${esc(label)}${n == null ? "" : ` <span class="n">${n}</span>`}</button>`;
  app.innerHTML = `
    <div class="row spread">
      <h1>Projects</h1>
      <a class="btn primary" href="${newHref}">+ New</a>
    </div>
    ${all.length ? `<div class="filters" role="group" aria-label="Show projects from">
      ${chip("all", "All", all.length)}${chip("unassigned", "Unassigned", count("unassigned"))}
      ${campaigns.map((c) => chip(c.id, c.name, count(c.id))).join("")}
    </div>` : ""}
    ${projects.length === 0 ? `
      <div class="card center">
        <h2>${all.length ? "Nothing here" : "No projects yet"}</h2>
        <p class="muted">A project holds one source video (about 20 minutes) for one campaign.</p>
        <a class="btn primary block" href="${newHref}">Create a project</a>
      </div>` : projects.map((p) => `
      <a class="card project" href="#/p/${esc(p.id)}">
        <div class="name">${esc(p.name)}</div>
        <div class="small muted">${esc(p.content_type_label)} · ${esc(fmtDate(p.created_at))}</div>
        <div class="badges">
          ${p.campaign_id ? `<span class="badge">${esc(p.campaign_name || "Campaign")}</span>` : `<span class="badge warn">Unassigned</span>`}
          <span class="badge ${p.has_video ? "ok" : "warn"}">${p.has_video ? "✓ Video" : "No video"}</span>
          ${p.youtube_reference ? `<span class="badge">YouTube link</span>` : ""}
        </div>
      </a>`).join("")}
    <div class="card">
      <div class="row spread small">
        <strong>Disk space</strong>
        <span class="muted">${fmtBytes(storage.disk_free)} free of ${fmtBytes(storage.disk_total)}</span>
      </div>
      <div class="meter${lowSpace ? " warn" : ""}" style="margin:8px 0">
        <div style="width:${usedPct.toFixed(1)}%"></div>
      </div>
      <p class="small muted" style="margin:0">Your projects use ${fmtBytes(storage.app_used)}. Each 20-minute video needs about 1–4 GB.
        ${lowSpace ? "Space is low: delete old projects before uploading another video." : ""}</p>
    </div>`;
  app.querySelectorAll("[data-filter]").forEach((b) => b.addEventListener("click", () => {
    setProjectFilter(b.dataset.filter);
    renderList();
  }));
}

function contentTypeChips(selected) {
  return `<div class="chips" role="radiogroup" aria-label="Content type">
    ${Object.entries(CONTENT_TYPES).map(([k, v]) => `
      <label class="chip"><input type="radio" name="content_type" value="${k}" ${k === selected ? "checked" : ""}>
      <span>${esc(v)}</span></label>`).join("")}
  </div>`;
}

async function renderNew(presetCampaign) {
  app.innerHTML = `<p class="muted center pad">Loading…</p>`;
  let campaigns = [];
  const here = location.hash;
  try { campaigns = (await api("GET", "/api/campaigns")).campaigns; } catch { /* still allow Unassigned */ }
  if (stale(here)) return;  // the user has moved to another screen meanwhile
  const preset = campaigns.find((c) => c.id === presetCampaign);
  const startType = preset && CONTENT_TYPES[preset.category] ? preset.category : "general";
  app.innerHTML = `
    <p style="margin:0 0 4px"><a href="${preset ? `#/c/${esc(preset.id)}` : "#/"}" class="small">‹ ${preset ? esc(preset.name) : "Projects"}</a></p>
    <h1>New project</h1>
    <form id="new-form" class="card stack">
      <div>
        <label class="field" for="campaign">Campaign</label>
        <select id="campaign" name="campaign_id" required>
          <option value="" disabled${preset ? "" : " selected"}>Choose a campaign…</option>
          ${campaigns.map((c) => `<option value="${esc(c.id)}" data-category="${esc(c.category)}"${preset && preset.id === c.id ? " selected" : ""}>${esc(c.name)}</option>`).join("")}
          <option value="none">No campaign yet (Unassigned)</option>
        </select>
        <p class="small muted" style="margin:6px 0 0">The project follows this campaign's rules only.
          ${campaigns.length ? "" : `No campaigns yet: <a href="#/campaigns/new">create one</a>.`}</p>
      </div>
      <div>
        <label class="field" for="name">Project name</label>
        <input id="name" name="name" type="text" maxlength="120" required
               placeholder="e.g. GTA 6 stream, 29 Nov" autocomplete="off">
      </div>
      <div>
        <span class="field" style="display:block;font-weight:600;margin-bottom:6px">Content type</span>
        ${contentTypeChips(startType)}
      </div>
      <div>
        <label class="field" for="brief">Project notes (optional)</label>
        <textarea id="brief" name="brief_text" maxlength="50000"
                  placeholder="Anything specific to this video. The campaign's brief and rules are on the campaign page."></textarea>
      </div>
      <button class="btn primary block" type="submit">Create project</button>
    </form>`;
  const form = document.getElementById("new-form");
  const select = document.getElementById("campaign");
  select.addEventListener("change", () => {
    const cat = select.selectedOptions[0] && select.selectedOptions[0].dataset.category;
    if (cat && CONTENT_TYPES[cat]) {
      const radio = form.querySelector(`input[name="content_type"][value="${cat}"]`);
      if (radio) radio.checked = true;
    }
  });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!select.value) { toast("Choose a campaign, or “No campaign yet”.", true); select.focus(); return; }
    const btn = form.querySelector("button[type=submit]");
    btn.disabled = true;
    const fd = new FormData(form);
    try {
      const p = await api("POST", "/api/projects", {
        name: fd.get("name"), content_type: fd.get("content_type"), brief_text: fd.get("brief_text"),
        campaign_id: select.value === "none" ? null : select.value,
      });
      location.hash = `#/p/${p.id}`;
    } catch (err) {
      toast(err.message, true);
      btn.disabled = false;
    }
  });
}

let projectCampaigns = [];
async function loadProject(id) {
  const here = location.hash;
  app.innerHTML = `<p class="muted center pad">Loading…</p>`;
  try {
    const [p, list] = await Promise.all([api("GET", `/api/projects/${id}`),
      api("GET", "/api/campaigns").catch(() => ({ campaigns: [] }))]);
    if (stale(here)) return;
    projectCampaigns = list.campaigns || [];
    renderProject(p);
  } catch (e) {
    if (stale(here)) return;
    app.innerHTML = `<div class="notice err">${esc(e.message)}</div>
      <p style="margin-top:12px"><a class="btn" href="#/">Back to projects</a></p>`;
  }
}

function renderProject(p) {
  const bUp = uploads.get(`${p.id}:brief`);

  app.innerHTML = `
    <p style="margin:0 0 4px"><a href="#/" class="small">‹ All projects</a></p>
    <h1 id="title" style="overflow-wrap:anywhere">${esc(p.name)}</h1>

    ${campaignCardHtml(p)}

    <section class="card stack">
      <div>
        <label class="field" for="pname">Name</label>
        <input id="pname" type="text" maxlength="120" value="${esc(p.name)}">
      </div>
      <div>
        <span style="display:block;font-weight:600;margin-bottom:6px">Content type</span>
        ${contentTypeChips(p.content_type)}
      </div>
    </section>

    ${sourceSectionHtml(p)}
    ${sourcePickerHtml(p)}

    <section class="card stack">
      <div>
        <div class="step-label">Step 2</div>
        <h2>Project notes</h2>
        <p class="small muted">Extra notes for this video only.${p.campaign
          ? ` The campaign's brief and rules are on <a href="#/c/${esc(p.campaign.id)}">${esc(p.campaign.name)}</a>.`
          : " Choose a campaign above to use its brief and rules."}</p>
      </div>
      <div>
        <label class="field" for="brief-text">Notes</label>
        <textarea id="brief-text" maxlength="50000" placeholder="Anything specific to this video…">${esc(p.brief_text)}</textarea>
        <div class="row" style="margin-top:8px">
          <button class="btn small" id="save-brief">Save notes</button>
          <span class="small muted" id="brief-saved"></span>
        </div>
        ${p.campaign && (p.brief_text || "").trim() ? `<button type="button" class="btn small" id="copy-notes" style="margin-top:8px">Copy notes into the campaign brief</button>` : ""}
      </div>
      ${p.brief_file ? `
        <div class="file-pill">
          <span class="small"><strong>${esc(p.brief_file.original_name)}</strong><br>
            <span class="muted">${fmtBytes(p.brief_file.size)}</span></span>
          <span class="row">
            <a class="btn small" href="/api/projects/${esc(p.id)}/brief-file?t=${Math.round(p.brief_file.uploaded_at * 1000)}" target="_blank" rel="noopener">Open</a>
            <button class="btn small danger" id="rm-brief">Remove</button>
          </span>
        </div>` : ""}
      ${bUp ? uploadPanelHtml(bUp) : `
        <label class="btn block">
          ${p.brief_file ? "Replace notes file" : "Attach a notes file (PDF, image or text)"}
          <input type="file" accept="${BRIEF_ACCEPT}" class="visually-hidden" data-pick="brief">
        </label>`}
    </section>

    ${captionsHtml(p)}

    ${complianceCardHtml(p)}

    ${statusHtml(p)}

    ${performanceHtml(p)}

    <button class="btn danger block" id="delete">Delete project</button>`;

  // name + content type autosave
  const nameEl = document.getElementById("pname");
  nameEl.addEventListener("change", async () => {
    try {
      const np = await api("PATCH", `/api/projects/${p.id}`, { name: nameEl.value });
      document.getElementById("title").textContent = np.name;
      p.name = np.name;
      toast("Name saved");
    } catch (e) { toast(e.message, true); nameEl.value = p.name; }
  });
  app.querySelectorAll('input[name="content_type"]').forEach((r) => r.addEventListener("change", async () => {
    try {
      await api("PATCH", `/api/projects/${p.id}`, { content_type: r.value });
      toast(`Content type: ${CONTENT_TYPES[r.value]}`);
    } catch (e) { toast(e.message, true); }
  }));

  // brief text
  const briefEl = document.getElementById("brief-text");
  const savedEl = document.getElementById("brief-saved");
  let savedText = p.brief_text || "";
  const saveBrief = async () => {
    if (briefEl.value === savedText) { savedEl.textContent = "Saved"; return; }
    try {
      await api("PATCH", `/api/projects/${p.id}`, { brief_text: briefEl.value });
      savedText = briefEl.value;
      savedEl.textContent = "Saved ✓";
    } catch (e) { toast(e.message, true); }
  };
  briefEl.addEventListener("input", () => { savedEl.textContent = briefEl.value === savedText ? "" : "Not saved yet"; });
  briefEl.addEventListener("blur", saveBrief);
  document.getElementById("save-brief").addEventListener("click", saveBrief);

  const rm = document.getElementById("rm-brief");
  if (rm) rm.addEventListener("click", async () => {
    if (!confirm("Remove the attached brief file?")) return;
    try { renderProject(await api("DELETE", `/api/projects/${p.id}/brief-file`)); }
    catch (e) { toast(e.message, true); }
  });

  // file pickers
  app.querySelectorAll("[data-pick]").forEach((input) => input.addEventListener("change", () => {
    const file = input.files && input.files[0];
    if (file) beginUpload(p.id, input.dataset.pick, file);
  }));

  document.getElementById("delete").addEventListener("click", async () => {
    if (!confirm(`Delete "${p.name}" and its uploaded files? This can't be undone.`)) return;
    stopImportWatch();
    for (const k of ["video", "brief"]) {
      const up = uploads.get(`${p.id}:${k}`);
      if (up) await up.cancel();
    }
    try {
      await api("DELETE", `/api/projects/${p.id}`);
      toast("Project deleted");
      location.hash = "#/";
    } catch (e) { toast(e.message, true); }
  });

  bindSource(p);
  bindProjectCampaign(p);
  mountUploads(app);
  loadCompliance(p);
}

// ------------------------------------------------------- source video (Step 1)

const SOURCE_NAMES = { direct: "a direct link", dropbox: "Dropbox", google_drive: "Google Drive" };
const TAB_KEY = "clipper-source-tab";

function getTab() {
  try { return localStorage.getItem(TAB_KEY) === "link" ? "link" : "upload"; } catch { return "upload"; }
}
function setTab(t) { try { localStorage.setItem(TAB_KEY, t); } catch { /* ignore */ } }

function videoHtml(p) {
  const v = p.video;
  const d = v.duration_seconds;
  const durWarn = d && (d < 5 * 60 || d > 30 * 60);
  const src = v.source
    ? `${esc(v.source_label)} · permission confirmed ${esc(fmtDate(v.source.permission_confirmed_at))}` : "";
  return `
    <video id="player" controls playsinline preload="metadata" src="/api/projects/${esc(p.id)}/video?t=${Math.round(v.uploaded_at * 1000)}"></video>
    <div class="small muted" id="video-info">${esc(videoInfoText(v))}</div>
    ${src ? `<div class="small muted" style="margin-top:2px">${src}</div>` : ""}
    ${durWarn ? `<div class="notice warn">This video is ${fmtDuration(d)} long. The clip finder is tuned for videos of about 20 minutes.</div>` : ""}`;
}

function youtubeGuideHtml(y) {
  const studio = `https://studio.youtube.com/video/${encodeURIComponent(y.video_id)}/edit`;
  return `
    <div class="notice warn"><strong>YouTube videos can't be imported automatically.</strong>
      YouTube's terms only allow downloads through YouTube's own features, so this app never
      downloads from YouTube. Get the authorised video file in one of these ways:</div>
    <details class="guide"><summary>It's my own video or livestream</summary>
      <ol>
        <li>Open <a href="${esc(studio)}" target="_blank" rel="noopener noreferrer">this video in YouTube Studio</a>.</li>
        <li>Tap <strong>⋮</strong> (Options) → <strong>Download</strong>. If you don't see it, tap <strong>aA</strong> in Safari's address bar → <strong>Request Desktop Website</strong>, or use a computer.</li>
        <li>The file goes to the Files app (Downloads). Come back here, tick the permission box, choose <strong>Upload file</strong> and select it.</li>
      </ol>
      <p class="small muted">Finished livestreams download the same way. Use Wi-Fi: the file passes through your phone.</p>
    </details>
    <details class="guide"><summary>It's the campaign's video</summary>
      <ol>
        <li>Open the campaign on Whop and find its source files or content link (often Google Drive or Dropbox).</li>
        <li>Copy that link, choose <strong>Paste link</strong> below, paste it and tap <strong>Check link</strong>.</li>
      </ol>
      <p class="small muted">Google Drive files must be shared as “Anyone with the link”.</p>
    </details>
    <details class="guide"><summary>Someone else gave me permission</summary>
      <p>Ask the owner to send you the original file as a Google Drive or Dropbox link, then paste it under
        <strong>Paste link</strong>. Their permission covers copyright, but YouTube's terms still don't allow
        other apps to download from YouTube.</p>
    </details>`;
}

function ytRefHtml(p) {
  const y = p.youtube_reference;
  const tags = [y.channel || "Channel not available", y.is_live ? "livestream" : "", y.is_short ? "Short" : ""]
    .filter(Boolean).map(esc).join(" · ");
  return `
    <div class="yt-ref stack" id="yt-ref">
      <div class="step-label">Original YouTube video · saved as reference</div>
      <a class="yt-card" href="${esc(y.canonical_url)}" target="_blank" rel="noopener noreferrer">
        <img src="${esc(y.thumbnail_url)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.remove()">
        <span><strong>${esc(y.title || "YouTube video")}</strong><span class="small muted">${tags}</span></span>
      </a>
      ${y.status !== "ok" ? `
        <div class="notice ${y.status === "restricted" ? "warn" : ""}">
          ${esc(y.message || "This video hasn't been confirmed with YouTube yet.")}
          ${y.lookup ? `<div class="small muted" style="margin-top:6px">Details: ${esc(y.lookup)}</div>` : ""}
          <div style="margin-top:8px"><button type="button" class="btn small" id="recheck-yt">Check again</button></div>
        </div>` : ""}
      ${p.has_video
        ? `<p class="small muted" style="margin:0">Clips will be made from your uploaded or imported file, not from YouTube.</p>`
        : youtubeGuideHtml(y)}
      <div><button class="btn small danger" id="rm-yt">Remove YouTube link</button></div>
    </div>`;
}

function lastImportErrorHtml(p) {
  const j = p.last_import;
  if (p.active_import || !j || j.status !== "error") return "";
  if (Date.now() / 1000 - j.updated_at > 1800) return "";
  try { if (sessionStorage.getItem(`dismiss-import:${j.id}`)) return ""; } catch { /* ignore */ }
  return `<div class="notice err" id="import-error"><strong>Import failed.</strong> ${esc(j.error)}
    <div style="margin-top:8px"><button class="btn small" data-dismiss-import="${esc(j.id)}">OK</button></div></div>`;
}

function importPanelHtml(job) {
  const pct = job.size ? Math.min(100, Math.floor((job.received / job.size) * 100)) : null;
  return `
    <div class="upload-box" id="import-box">
      <div class="row spread">
        <strong class="small" style="overflow-wrap:anywhere" data-f="name">${esc(job.filename || `Link from ${job.source_name}`)}</strong>
        <span class="small muted" data-f="pct">${pct == null ? "" : pct + "%"}</span>
      </div>
      <div class="meter${pct == null ? " indeterminate" : ""}" style="margin-top:8px"><div data-f="bar" style="width:${pct || 0}%"></div></div>
      <div class="upload-stats"><span data-f="bytes">${importBytes(job)}</span><span data-f="speed"></span></div>
      <p class="small muted" data-f="msg" style="margin:6px 0 0">${importMessage(job)}</p>
      <div class="row" style="margin-top:10px"><button class="btn small danger" id="cancel-import">Cancel import</button></div>
    </div>`;
}

function importBytes(job) {
  return job.status === "checking" ? "" : `${fmtBytes(job.received)}${job.size ? " of " + fmtBytes(job.size) : ""}`;
}

function importMessage(job) {
  if (job.status === "checking") return "Checking the link…";
  return "Importing on the server. You can lock your phone or leave this page; it keeps going.";
}

function sourceSectionHtml(p) {
  const v = p.video;
  const vUp = uploads.get(`${p.id}:video`);
  const tab = getTab();
  let body;
  if (vUp) body = uploadPanelHtml(vUp);
  else if (p.active_import) body = importPanelHtml(p.active_import);
  else body = `
    <div class="tabs" role="tablist" aria-label="How to add the video">
      <button type="button" role="tab" class="tab" id="tab-upload" aria-selected="${tab === "upload"}" data-tab="upload">Upload file</button>
      <button type="button" role="tab" class="tab" id="tab-link" aria-selected="${tab === "link"}" data-tab="link">Paste link</button>
    </div>
    <label class="check" id="perm-label">
      <input type="checkbox" id="perm">
      <span>I own this video or have permission to use it for this campaign.</span>
    </label>
    <div data-panel="upload" role="tabpanel" aria-labelledby="tab-upload" ${tab === "upload" ? "" : "hidden"}>
      <button type="button" class="btn ${v ? "" : "primary"} block" id="pick-video">${v ? "Replace video" : "Choose video file"}</button>
      <input type="file" accept="${VIDEO_ACCEPT}" class="visually-hidden" id="video-file" tabindex="-1" aria-hidden="true">
      <p class="small muted" style="margin:8px 0 0">MP4 or MOV, up to 8 GB. Tip: choose <strong>Browse → Files</strong>
        rather than the Photos library, which can shrink the video before upload.</p>
    </div>
    <div data-panel="link" role="tabpanel" aria-labelledby="tab-link" ${tab === "link" ? "" : "hidden"}>
      <label class="field" for="link-input">Video link</label>
      <input id="link-input" type="url" inputmode="url" autocomplete="off" autocapitalize="off"
             autocorrect="off" spellcheck="false" placeholder="YouTube, Google Drive, Dropbox or .mp4 link">
      <div class="row" style="margin-top:8px">
        <button type="button" class="btn small" id="paste-link">Paste</button>
        <button type="button" class="btn small primary" id="check-link">Check link</button>
      </div>
      <p class="small muted" style="margin:8px 0 0">Direct MP4/MOV, Dropbox and public Google Drive links are imported
        by the server. YouTube links are identified and saved as a reference, never downloaded.</p>
      <div id="link-result" class="stack" style="margin-top:10px" aria-live="polite"></div>
    </div>`;
  return `
    <section class="card stack" id="source">
      <div>
        <div class="step-label">Step 1</div>
        <h2>Source video</h2>
        <p class="small muted">About 20 minutes, that you own or have permission to use.</p>
      </div>
      ${v ? videoHtml(p) : ""}
      ${p.youtube_reference ? ytRefHtml(p) : ""}
      ${lastImportErrorHtml(p)}
      ${body}
    </section>`;
}

function needPermission() {
  const label = document.getElementById("perm-label");
  toast("Tick the permission box first.", true);
  if (label) {
    label.classList.add("attention");
    label.scrollIntoView({ behavior: "smooth", block: "center" });
    setTimeout(() => label.classList.remove("attention"), 2500);
  }
}

function fileFoundHtml(res) {
  const f = res.file;
  const header = f.needs_confirmation
    ? `<div class="notice ok"><strong>✓ Google Drive file found</strong><br>
        <span class="small">Google needs your confirmation before it releases large files.</span></div>`
    : `<div class="notice ok"><strong>✓ Video file found</strong><br>
        <span class="small" style="overflow-wrap:anywhere">${esc(f.filename)} · ${f.size ? fmtBytes(f.size) : "size unknown"} · from ${esc(SOURCE_NAMES[res.kind] || "a link")}</span></div>`;
  return `
    ${header}
    ${f.size && f.size > 8 * 1024 ** 3 ? `<div class="notice err">This file is larger than the 8 GB limit.</div>` : ""}
    ${!f.needs_confirmation && !f.resumable ? `<p class="small muted" style="margin:0">This website doesn't support resuming, so if the import is interrupted it starts again.</p>` : ""}
    ${f.needs_confirmation ? `
      <div class="notice warn">${esc(f.confirmation_message)}</div>
      <label class="check"><input type="checkbox" id="dl-anyway"><span><strong>Download anyway.</strong> I trust where this file came from.</span></label>` : ""}
    <button type="button" class="btn primary block" id="start-import">Import video</button>`;
}

async function checkLink(p) {
  const input = document.getElementById("link-input");
  const out = document.getElementById("link-result");
  const btn = document.getElementById("check-link");
  const url = input.value.trim();
  if (!url) { out.innerHTML = `<div class="notice err">Paste a link first.</div>`; return; }
  btn.disabled = true;
  out.innerHTML = `<p class="small muted" style="margin:0">Checking the link…</p>`;
  try {
    const res = await api("POST", `/api/projects/${p.id}/check-link`, { url });
    if (res.kind === "youtube") {
      toast("YouTube video identified and saved as reference");
      renderProject(res.project);
      const ref = document.getElementById("yt-ref");
      if (ref) ref.scrollIntoView({ behavior: "smooth", block: "start" });
      return;
    }
    out.innerHTML = fileFoundHtml(res);
    document.getElementById("start-import").addEventListener("click", () => startImport(p, res));
  } catch (e) {
    const details = e.data && e.data.details ? `<div class="small muted" style="margin-top:6px">Details: ${esc(e.data.details)}</div>` : "";
    out.innerHTML = `<div class="notice err">${esc(e.message)}${details}</div>`;
  } finally {
    btn.disabled = false;
  }
}

async function startImport(p, res) {
  if (!document.getElementById("perm").checked) return needPermission();
  const needs = res.file.needs_confirmation;
  if (needs && !document.getElementById("dl-anyway").checked) {
    toast("Tick “Download anyway” to continue, or upload the file instead.", true);
    return;
  }
  const btn = document.getElementById("start-import");
  btn.disabled = true;
  try {
    const job = await api("POST", `/api/projects/${p.id}/imports`, {
      url: res.url, permission_confirmed: true, download_anyway: !!needs,
    });
    // Show the progress panel straight away and follow the import until it ends.
    renderProject({ ...p, active_import: job });
  } catch (e) {
    btn.disabled = false;
    document.getElementById("link-result").insertAdjacentHTML("beforeend",
      `<div class="notice err">${esc(e.message)}</div>`);
  }
}

let importTimer = null;
function stopImportWatch() { clearTimeout(importTimer); importTimer = null; }

function watchImport(pid, jobId) {
  stopImportWatch();
  const samples = [];
  const tick = async () => {
    if (location.hash !== `#/p/${pid}`) return stopImportWatch();
    const box = document.getElementById("import-box");
    let job;
    try {
      job = await api("GET", `/api/imports/${jobId}`);
    } catch (e) {
      if (box) box.querySelector('[data-f="msg"]').textContent = "Can't reach the server right now. Retrying…";
      importTimer = setTimeout(tick, 3000);
      return;
    }
    if (job.status === "done") { stopImportWatch(); toast("Video imported ✓"); return loadProject(pid); }
    if (job.status === "error" || job.status === "cancelled") {
      stopImportWatch();
      if (job.status === "cancelled") toast("Import cancelled");
      return loadProject(pid);
    }
    if (box) {
      const now = Date.now();
      samples.push([now, job.received]);
      while (samples.length > 2 && now - samples[0][0] > 15000) samples.shift();
      const [t0, r0] = samples[0];
      const speed = now > t0 ? (job.received - r0) / ((now - t0) / 1000) : 0;
      const pct = job.size ? Math.min(100, (job.received / job.size) * 100) : null;
      box.querySelector('[data-f="name"]').textContent = job.filename || `Link from ${job.source_name}`;
      box.querySelector('[data-f="pct"]').textContent = pct == null ? "" : `${Math.floor(pct)}%`;
      box.querySelector(".meter").classList.toggle("indeterminate", pct == null);
      box.querySelector('[data-f="bar"]').style.width = `${pct || 0}%`;
      box.querySelector('[data-f="bytes"]').textContent = importBytes(job);
      box.querySelector('[data-f="speed"]').textContent = speed > 0
        ? `${fmtBytes(speed)}/s${job.size ? " · " + fmtEta((job.size - job.received) / speed) : ""}` : "";
      box.querySelector('[data-f="msg"]').textContent = importMessage(job);
    }
    importTimer = setTimeout(tick, 1000);
  };
  importTimer = setTimeout(tick, 500);
}

function bindSource(p) {
  // tabs
  app.querySelectorAll("[data-tab]").forEach((b) => b.addEventListener("click", () => {
    const t = b.dataset.tab;
    setTab(t);
    app.querySelectorAll("[data-tab]").forEach((x) => x.setAttribute("aria-selected", String(x === b)));
    app.querySelectorAll("[data-panel]").forEach((panel) => { panel.hidden = panel.dataset.panel !== t; });
  }));

  // upload: permission first, then the file picker
  const pick = document.getElementById("pick-video");
  const fileInput = document.getElementById("video-file");
  if (pick) pick.addEventListener("click", () => {
    if (!document.getElementById("perm").checked) return needPermission();
    fileInput.value = "";
    fileInput.click();
  });
  if (fileInput) fileInput.addEventListener("change", () => {
    const file = fileInput.files && fileInput.files[0];
    if (file) beginUpload(p.id, "video", file);
  });

  // link
  const input = document.getElementById("link-input");
  if (input) {
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); checkLink(p); } });
    input.addEventListener("input", () => { document.getElementById("link-result").innerHTML = ""; });
    document.getElementById("check-link").addEventListener("click", () => checkLink(p));
    document.getElementById("paste-link").addEventListener("click", async () => {
      try {
        const text = await navigator.clipboard.readText();
        if (text) { input.value = text.trim(); checkLink(p); }
      } catch {
        input.focus();
        toast("Long-press the link box and tap Paste.");
      }
    });
  }

  // YouTube reference
  const recheck = document.getElementById("recheck-yt");
  if (recheck) recheck.addEventListener("click", async () => {
    recheck.disabled = true;
    recheck.textContent = "Checking…";
    try {
      const res = await api("POST", `/api/projects/${p.id}/check-link`, { url: p.youtube_reference.url });
      renderProject(res.project);
      toast(res.youtube.status === "ok" ? "YouTube video confirmed ✓" : "Still couldn't confirm it with YouTube");
    } catch (e) {
      toast(e.message, true);
      recheck.disabled = false;
      recheck.textContent = "Check again";
    }
  });
  const rmYt = document.getElementById("rm-yt");
  if (rmYt) rmYt.addEventListener("click", async () => {
    if (!confirm("Remove the saved YouTube link from this project?")) return;
    try { renderProject(await api("DELETE", `/api/projects/${p.id}/youtube`)); }
    catch (e) { toast(e.message, true); }
  });

  // import progress / errors
  const dismiss = app.querySelector("[data-dismiss-import]");
  if (dismiss) dismiss.addEventListener("click", () => {
    try { sessionStorage.setItem(`dismiss-import:${dismiss.dataset.dismissImport}`, "1"); } catch { /* ignore */ }
    document.getElementById("import-error").remove();
  });
  if (p.active_import) {
    document.getElementById("cancel-import").addEventListener("click", async (e) => {
      if (!confirm("Cancel this import?")) return;
      e.target.disabled = true;
      try { await api("DELETE", `/api/imports/${p.active_import.id}`); }
      catch (err) { toast(err.message, true); e.target.disabled = false; }
    });
    watchImport(p.id, p.active_import.id);
  }

  // The phone reads the source video's length and size (width × height) and saves them.
  const player = document.getElementById("player");
  if (player && p.video && (!p.video.duration_seconds || !p.video.width)) {
    player.addEventListener("loadedmetadata", async () => {
      const patch = {};
      if (!p.video.duration_seconds && isFinite(player.duration) && player.duration > 0) patch.video_duration_seconds = player.duration;
      if (!p.video.width && player.videoWidth > 0 && player.videoHeight > 0) {
        patch.video_width = player.videoWidth;
        patch.video_height = player.videoHeight;
      }
      if (!Object.keys(patch).length) return;
      try {
        const np = await api("PATCH", `/api/projects/${p.id}`, patch);
        p.video = np.video;
        const info = document.getElementById("video-info");
        if (info) info.textContent = videoInfoText(np.video);
      } catch { /* not important */ }
    }, { once: true });
  }
}

function videoInfoText(v) {
  const size = v.width ? ` · ${v.width}×${v.height} source` : "";
  return `${v.original_name} · ${fmtBytes(v.size)} · ${v.duration_seconds ? fmtDuration(v.duration_seconds) : "length shown after you play it"}${size}`;
}

// ------------------------------------------------------------------ router

function updateNav(h) {
  const section = /^#\/(campaigns|c\/)/.test(h) ? "campaigns"
    : /^#\/(settings|trash)/.test(h) ? "settings" : "projects";
  document.querySelectorAll("[data-nav]").forEach((a) => {
    if (a.dataset.nav === section) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
}

function route() {
  const h = location.hash || "#/";
  let m;
  updateNav(h);
  // Campaign screens live in campaigns.js.
  if (h === "#/campaigns") return renderCampaignList();
  if (h === "#/campaigns/new") return renderCampaignNew();
  if ((m = h.match(/^#\/c\/([a-f0-9]{16})$/))) return loadCampaign(m[1]);
  if (h === "#/settings") return renderSettings();
  if (h === "#/settings/guidelines") return renderGuidelinesPage();
  if (h === "#/trash") return renderTrash();
  if (h === "#/new") return renderNew();
  if ((m = h.match(/^#\/new\/([a-f0-9]{16})$/))) return renderNew(m[1]);
  if ((m = h.match(/^#\/p\/([a-f0-9]{16})$/))) return loadProject(m[1]);
  return renderList();
}

window.addEventListener("hashchange", () => { window.scrollTo(0, 0); route(); });
// Wait until every script (including campaigns.js) has loaded.
window.addEventListener("DOMContentLoaded", () => {
  checkServerVersion();
  route();
});
