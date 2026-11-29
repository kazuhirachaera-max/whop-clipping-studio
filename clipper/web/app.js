/* Clipping Studio: Phase 1 front end (projects + resumable uploads). No libraries. */
"use strict";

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
      URL.revokeObjectURL(url);
      v.removeAttribute("src");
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
      duration_seconds: this.duration,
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

async function renderList() {
  app.innerHTML = `<p class="muted center pad">Loading projects…</p>`;
  let data, storage;
  try {
    [data, storage] = await Promise.all([api("GET", "/api/projects"), api("GET", "/api/storage")]);
  } catch (e) {
    app.innerHTML = `<div class="notice err">${esc(e.message)}</div>
      <p style="margin-top:12px"><button class="btn" onclick="route()">Try again</button></p>`;
    return;
  }
  const projects = data.projects;
  const usedPct = storage.disk_total ? (1 - storage.disk_free / storage.disk_total) * 100 : 0;
  const lowSpace = storage.disk_free < 3 * 1024 ** 3;
  app.innerHTML = `
    <div class="row spread">
      <h1>Projects</h1>
      <a class="btn primary" href="#/new">+ New</a>
    </div>
    ${projects.length === 0 ? `
      <div class="card center">
        <h2>No projects yet</h2>
        <p class="muted">A project holds one video (about 20 minutes) and its campaign brief.</p>
        <a class="btn primary block" href="#/new">Create your first project</a>
      </div>` : projects.map((p) => `
      <a class="card project" href="#/p/${esc(p.id)}">
        <div class="name">${esc(p.name)}</div>
        <div class="small muted">${esc(p.content_type_label)} · ${esc(fmtDate(p.created_at))}</div>
        <div class="badges">
          <span class="badge ${p.has_video ? "ok" : "warn"}">${p.has_video ? "✓ Video" : "No video"}</span>
          <span class="badge ${p.has_brief ? "ok" : "warn"}">${p.has_brief ? "✓ Brief" : "No brief"}</span>
          ${p.ready ? `<span class="badge ok">Ready</span>` : ""}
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
}

function contentTypeChips(selected) {
  return `<div class="chips" role="radiogroup" aria-label="Content type">
    ${Object.entries(CONTENT_TYPES).map(([k, v]) => `
      <label class="chip"><input type="radio" name="content_type" value="${k}" ${k === selected ? "checked" : ""}>
      <span>${esc(v)}</span></label>`).join("")}
  </div>`;
}

function renderNew() {
  app.innerHTML = `
    <h1>New project</h1>
    <form id="new-form" class="card stack">
      <div>
        <label class="field" for="name">Project name</label>
        <input id="name" name="name" type="text" maxlength="120" required
               placeholder="e.g. GTA 6 stream, 29 Nov" autocomplete="off">
      </div>
      <div>
        <span class="field" style="display:block;font-weight:600;margin-bottom:6px">Content type</span>
        ${contentTypeChips("general")}
      </div>
      <div>
        <label class="field" for="brief">Campaign brief (optional now)</label>
        <textarea id="brief" name="brief_text" maxlength="50000"
                  placeholder="Paste the campaign rules here. You can also attach a PDF or screenshot on the next screen."></textarea>
      </div>
      <button class="btn primary block" type="submit">Create project</button>
    </form>`;
  const form = document.getElementById("new-form");
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = form.querySelector("button[type=submit]");
    btn.disabled = true;
    const fd = new FormData(form);
    try {
      const p = await api("POST", "/api/projects", {
        name: fd.get("name"), content_type: fd.get("content_type"), brief_text: fd.get("brief_text"),
      });
      location.hash = `#/p/${p.id}`;
    } catch (err) {
      toast(err.message, true);
      btn.disabled = false;
    }
  });
}

async function loadProject(id) {
  app.innerHTML = `<p class="muted center pad">Loading…</p>`;
  try {
    renderProject(await api("GET", `/api/projects/${id}`));
  } catch (e) {
    app.innerHTML = `<div class="notice err">${esc(e.message)}</div>
      <p style="margin-top:12px"><a class="btn" href="#/">Back to projects</a></p>`;
  }
}

function renderProject(p) {
  const vUp = uploads.get(`${p.id}:video`);
  const bUp = uploads.get(`${p.id}:brief`);
  const v = p.video;
  const durWarn = v && v.duration_seconds && (v.duration_seconds < 5 * 60 || v.duration_seconds > 30 * 60);

  app.innerHTML = `
    <p style="margin:0 0 4px"><a href="#/" class="small">‹ All projects</a></p>
    <h1 id="title" style="overflow-wrap:anywhere">${esc(p.name)}</h1>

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

    <section class="card stack">
      <div>
        <div class="step-label">Step 1</div>
        <h2>Source video</h2>
        <p class="small muted">MP4 or MOV, about 20 minutes. Up to ${fmtBytes(8 * 1024 ** 3)}.</p>
      </div>
      ${v ? `
        <video controls playsinline preload="metadata" src="/api/projects/${esc(p.id)}/video?t=${Math.round(v.uploaded_at * 1000)}"></video>
        <div class="small muted">${esc(v.original_name)} · ${fmtBytes(v.size)} · ${fmtDuration(v.duration_seconds)}</div>
        ${durWarn ? `<div class="notice warn">This video is ${fmtDuration(v.duration_seconds)} long. The clip finder is tuned for videos of about 20 minutes.</div>` : ""}
      ` : ""}
      ${vUp ? uploadPanelHtml(vUp) : `
        <label class="btn ${v ? "" : "primary"} block">
          ${v ? "Replace video" : "Choose video"}
          <input type="file" accept="${VIDEO_ACCEPT}" class="visually-hidden" data-pick="video">
        </label>
        ${v ? "" : `<p class="small muted" style="margin:0">Tip: choose <strong>Browse → Files</strong> rather than the Photos library.
          Photos can shrink the video before it uploads.</p>`}
      `}
    </section>

    <section class="card stack">
      <div>
        <div class="step-label">Step 2</div>
        <h2>Campaign brief</h2>
        <p class="small muted">Paste the rules as text, attach the brief (PDF, screenshot or text file), or both.</p>
      </div>
      <div>
        <label class="field" for="brief-text">Brief text</label>
        <textarea id="brief-text" maxlength="50000" placeholder="Paste campaign rules, required hashtags, banned words…">${esc(p.brief_text)}</textarea>
        <div class="row" style="margin-top:8px">
          <button class="btn small" id="save-brief">Save text</button>
          <span class="small muted" id="brief-saved"></span>
        </div>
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
          ${p.brief_file ? "Replace brief file" : "Attach brief file"}
          <input type="file" accept="${BRIEF_ACCEPT}" class="visually-hidden" data-pick="brief">
        </label>`}
    </section>

    <section class="card">
      <div class="step-label">Status</div>
      <ul class="checklist">
        <li class="${p.has_video ? "done" : "todo"}"><span class="mark">${p.has_video ? "✓" : "○"}</span>Video uploaded</li>
        <li class="${p.has_brief ? "done" : "todo"}"><span class="mark">${p.has_brief ? "✓" : "○"}</span>Campaign brief added</li>
        <li class="todo"><span class="mark">○</span><span>Find 5 moments <span class="muted small">(coming in a later phase)</span></span></li>
      </ul>
      ${p.ready ? `<p class="small muted" style="margin:10px 0 0">Everything Phase 1 needs is here. Analysis and clip-making come in the next phases.</p>` : ""}
    </section>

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

  mountUploads(app);
}

// ------------------------------------------------------------------ router

function route() {
  const h = location.hash || "#/";
  let m;
  if (h === "#/new") return renderNew();
  if ((m = h.match(/^#\/p\/([a-f0-9]{16})$/))) return loadProject(m[1]);
  return renderList();
}

window.addEventListener("hashchange", () => { window.scrollTo(0, 0); route(); });
api("GET", "/api/health").catch(() => {});
route();
