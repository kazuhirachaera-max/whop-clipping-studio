/* Clipping Studio: campaign screens (milestone 2). Uses helpers from app.js:
   app, api, esc, toast, fmtDate, fmtBytes, route. No libraries. */
"use strict";

const CAMPAIGN_CATEGORIES_FALLBACK = {
  gaming: "Gaming", podcast: "Podcast", interview: "Interview", business: "Business & entrepreneurship",
  motivation_lifestyle: "Motivation & lifestyle", education: "Education", influencer: "Influencers & creators",
  product_promotion: "Product promotion", general: "General", other: "Other",
};
const PLATFORM_LABELS = { tiktok: "TikTok", instagram: "Instagram", youtube: "YouTube",
  x: "X (Twitter)", facebook: "Facebook", snapchat: "Snapchat" };
const SOURCE_TYPE_LABELS = { youtube_channel: "YouTube channel", youtube_video: "YouTube video",
  drive: "Google Drive", dropbox: "Dropbox", website: "Website", other: "Other platform" };
const GUIDELINE_MODE_LABELS = { inherit: "Use global setting", required: "Required",
  recommended: "Recommended", off: "Off" };
let campaignCategories = CAMPAIGN_CATEGORIES_FALLBACK;

// What each rule group looks like as a form. Empty / "Not set" means not checked.
const RULE_GROUPS = [
  { key: "content", title: "Content", fields: [
    { k: "sources_only", t: "tri", label: "Only use this campaign's content sources" },
    { k: "approved_categories", t: "list", label: "Approved content categories", ph: "e.g. GTA 6" },
    { k: "excluded_topics", t: "list", label: "Excluded topics", ph: "e.g. GTA 5" },
    { k: "prohibited_content", t: "list", label: "Prohibited content", ph: "e.g. No negativity toward the creator" },
    { k: "creator_restrictions", t: "textarea", label: "Creator or channel restrictions" },
    { k: "freshness", t: "group", label: "Content freshness", fields: [
      { k: "mode", t: "select", label: "Freshness", options: [[null, "Not set"], ["any", "Any age"],
        ["new_only", "New uploads only"], ["after_date", "Uploaded after a date"], ["max_age", "Maximum age"]] },
      { k: "after_date", t: "date", label: "Uploaded after" },
      { k: "max_age_days", t: "int", label: "Maximum age (days)" },
    ] },
    { k: "duplicates", t: "group", label: "Duplicates", fields: [
      { k: "no_reposts", t: "tri", label: "No reposting the same clips" },
      { k: "unique_edit_required", t: "tri", label: "A genuinely unique edit is required" },
    ] },
  ] },
  { key: "clip", title: "Clips", note: "These describe the final clips. They're checked once clips are rendered (a later phase).", fields: [
    { k: "min_seconds", t: "num", label: "Shortest clip (seconds)" },
    { k: "max_seconds", t: "num", label: "Longest clip (seconds)" },
    { k: "preferred_seconds", t: "num", label: "Preferred length (seconds)" },
    { k: "clips_required", t: "int", label: "Number of clips required" },
    { k: "aspect_ratio", t: "select", label: "Aspect ratio", options: [[null, "Not set"], ["9:16", "9:16 vertical"],
      ["16:9", "16:9 landscape"], ["1:1", "1:1 square"], ["4:5", "4:5 portrait"]] },
    { k: "min_resolution", t: "text", label: "Minimum resolution", ph: "e.g. 1080x1920" },
    { k: "platforms", t: "multi", label: "Platforms", options: Object.entries(PLATFORM_LABELS) },
  ] },
  { key: "caption", title: "Captions", fields: [
    { k: "first_line", t: "group", label: "Required first line", fields: [
      { k: "tiktok", t: "text", label: "TikTok", ph: "e.g. @creator" },
      { k: "instagram", t: "text", label: "Instagram", ph: "e.g. @creator" },
      { k: "youtube", t: "text", label: "YouTube", ph: "e.g. @creator" },
      { k: "any", t: "text", label: "Every platform", ph: "Leave empty if it differs per platform" },
    ] },
    { k: "required_mentions", t: "list", label: "Required mentions", ph: "@account" },
    { k: "required_hashtags", t: "list", label: "Required hashtags", ph: "#hashtag" },
    { k: "prohibited_phrases", t: "list", label: "Prohibited words or phrases", ph: "word or #hashtag" },
    { k: "min_length", t: "int", label: "Shortest caption (characters)" },
    { k: "max_length", t: "int", label: "Longest caption (characters)" },
    { k: "language", t: "text", label: "Caption language", ph: "e.g. English" },
    { k: "style", t: "textarea", label: "Caption style" },
    { k: "unique_caption_required", t: "tri", label: "Captions must be your own (no copying or rewording)" },
  ] },
  { key: "branding", title: "Branding", note: "Upload and place the campaign logo in the Logo & branding section.", fields: [
    { k: "logo_required", t: "tri", label: "Campaign logo required in clips" },
    { k: "prohibited_logos", t: "list", label: "Prohibited external logos", ph: "e.g. a sponsor name" },
    { k: "prohibited_logo_severity", t: "select", label: "If a prohibited logo is found", options: [
      ["warning", "Warning"], ["fail", "Fail"]] },
  ] },
  { key: "performance", title: "Performance", note: "Only checkable after posting, using stats you enter. Audience tier always needs your manual check.", fields: [
    { k: "min_engagement_rate_pct", t: "num", label: "Minimum engagement rate (%)", step: "0.01" },
    { k: "engagement_formula", t: "formula", label: "Engagement formula" },
    { k: "audience_tier", t: "text", label: "Audience tier", ph: "e.g. T1" },
    { k: "account_requirements", t: "textarea", label: "Account requirements" },
    { k: "other", t: "textarea", label: "Other performance requirements" },
  ] },
  { key: "submission", title: "Submission", fields: [
    { k: "prohibited_post_types", t: "list", label: "Prohibited post types", ph: "e.g. Story shares" },
    { k: "instructions", t: "textarea", label: "Submission instructions" },
  ] },
  { key: "additional", title: "Additional", fields: [
    { k: "custom_instructions", t: "textarea", label: "Custom campaign instructions" },
    { k: "special_restrictions", t: "textarea", label: "Special restrictions" },
    { k: "editor_notes", t: "textarea", label: "Notes for the clip editor" },
  ] },
];

// ------------------------------------------------------------------ small helpers

function getPath(obj, path) {
  return path.split(".").reduce((o, k) => (o == null ? undefined : o[k]), obj);
}
function setPath(obj, path, value) {
  const keys = path.split(".");
  let o = obj;
  keys.slice(0, -1).forEach((k) => { o[k] = o[k] && typeof o[k] === "object" ? o[k] : {}; o = o[k]; });
  o[keys[keys.length - 1]] = value;
}
function openKey(cid) { return `clipper-open:${cid}`; }
function getOpen(cid) {
  try { return JSON.parse(sessionStorage.getItem(openKey(cid)) || "[]"); } catch { return []; }
}
function rememberOpen(cid) {
  const open = [...app.querySelectorAll("details[data-sec][open]")].map((d) => d.dataset.sec);
  try { sessionStorage.setItem(openKey(cid), JSON.stringify(open)); } catch { /* ignore */ }
}
function sec(id, title, body, opts = {}) {
  const open = opts.open ? " open" : "";
  const badge = opts.badge ? `<span class="badge${opts.badgeClass ? " " + opts.badgeClass : ""}">${esc(opts.badge)}</span>` : "";
  return `<details class="card sec" data-sec="${esc(id)}"${open}>
    <summary><span>${esc(title)}</span>${badge}</summary>
    <div class="sec-body stack">${body}</div></details>`;
}
function categoryOptions(selected) {
  return Object.entries(campaignCategories).map(([k, v]) =>
    `<option value="${esc(k)}"${k === selected ? " selected" : ""}>${esc(v)}</option>`).join("");
}
async function loadCategories() {
  try {
    const data = await api("GET", "/api/campaigns");
    campaignCategories = data.categories || campaignCategories;
    return data;
  } catch (e) { return null; }
}

// ------------------------------------------------------------------ list

async function renderCampaignList() {
  const here = location.hash;
  app.innerHTML = `<p class="muted center pad">Loading campaigns…</p>`;
  const data = await loadCategories();
  if (stale(here)) return;  // the user has moved to another screen meanwhile
  if (!data) {
    app.innerHTML = `<div class="notice err">Can't load campaigns. Check the Codespace is running.</div>
      <p style="margin-top:12px"><button class="btn" onclick="route()">Try again</button></p>`;
    return;
  }
  const list = data.campaigns;
  const hasExample = list.some((c) => c.is_example);
  app.innerHTML = `
    <div class="row spread">
      <h1>Campaigns</h1>
      <a class="btn primary" href="#/campaigns/new">+ New</a>
    </div>
    <p class="small muted">Each campaign keeps its own sources, brief and rules. Nothing is shared between campaigns.</p>
    ${list.length === 0 ? `
      <div class="card center stack">
        <h2>No campaigns yet</h2>
        <p class="muted">Create one for each Whop Content Rewards campaign you join.</p>
        <a class="btn primary block" href="#/campaigns/new">Create a campaign</a>
        <button class="btn block" id="add-example">Add the example campaign</button>
      </div>` : list.map((c) => `
      <a class="card project" href="#/c/${esc(c.id)}">
        <div class="name">${esc(c.name)}</div>
        <div class="small muted">${esc(c.category_label)}${c.topic ? " · " + esc(c.topic) : ""}${c.creator ? " · " + esc(c.creator) : ""}</div>
        <div class="badges">
          ${c.is_example ? `<span class="badge">Example</span>` : ""}
          ${c.status === "paused" ? `<span class="badge warn">Paused</span>` : ""}
          <span class="badge">${c.project_count} project${c.project_count === 1 ? "" : "s"}</span>
          <span class="badge">${c.source_count} source${c.source_count === 1 ? "" : "s"}</span>
        </div>
      </a>`).join("")}
    <div class="row" style="margin-top:6px">
      ${list.length && !hasExample ? `<button class="btn small" id="add-example">Add the example campaign</button>` : ""}
      ${data.trash_count ? `<a class="btn small" href="#/trash">Recently deleted (${data.trash_count})</a>` : ""}
    </div>`;
  const ex = document.getElementById("add-example");
  if (ex) ex.addEventListener("click", async () => {
    ex.disabled = true;
    try {
      const c = await api("POST", "/api/campaigns/example");
      toast("Example campaign added");
      location.hash = `#/c/${c.id}`;
    } catch (e) { toast(e.message, true); ex.disabled = false; }
  });
}

// ------------------------------------------------------------------ create

async function renderCampaignNew() {
  const here = location.hash;
  await loadCategories();
  if (stale(here)) return;  // the user has moved to another screen meanwhile
  app.innerHTML = `
    <p style="margin:0 0 4px"><a href="#/campaigns" class="small">‹ Campaigns</a></p>
    <h1>New campaign</h1>
    <form id="cnew" class="card stack">
      <div><label class="field" for="c-name">Campaign name</label>
        <input id="c-name" name="name" type="text" maxlength="120" required autocomplete="off" placeholder="e.g. Podcast clips for Some Show"></div>
      <div><label class="field" for="c-cat">Category</label>
        <select id="c-cat" name="category">${categoryOptions("general")}</select></div>
      <div><label class="field" for="c-topic">Topic or game <span class="muted small">(optional)</span></label>
        <input id="c-topic" name="topic" type="text" maxlength="80" autocomplete="off" placeholder="e.g. GTA 6"></div>
      <div><label class="field" for="c-creator">Creator or brand <span class="muted small">(optional)</span></label>
        <input id="c-creator" name="creator" type="text" maxlength="120" autocomplete="off"></div>
      <p class="small muted" style="margin:0">The new campaign starts with no rules. Add its brief and rules on the next screen.</p>
      <button class="btn primary block" type="submit">Create campaign</button>
    </form>`;
  const form = document.getElementById("cnew");
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = form.querySelector("button[type=submit]");
    btn.disabled = true;
    const fd = new FormData(form);
    try {
      const c = await api("POST", "/api/campaigns", {
        name: fd.get("name"), category: fd.get("category"), topic: fd.get("topic"), creator: fd.get("creator"),
      });
      location.hash = `#/c/${c.id}`;
    } catch (err) { toast(err.message, true); btn.disabled = false; }
  });
}

// ------------------------------------------------------------------ campaign page

const campaignProjects = {};  // cid → projects in that campaign (for the Projects section and logo preview)
async function loadCampaign(cid) {
  const here = location.hash;
  app.innerHTML = `<p class="muted center pad">Loading…</p>`;
  await loadCategories();
  try {
    const [c, plist] = await Promise.all([api("GET", `/api/campaigns/${cid}`),
      api("GET", `/api/projects?campaign=${cid}`).catch(() => ({ projects: [] }))]);
    if (stale(here)) return;
    campaignProjects[cid] = plist.projects;
    renderCampaign(c);
  } catch (e) {
    if (stale(here)) return;
    app.innerHTML = `<div class="notice err">${esc(e.message)}</div>
      <p style="margin-top:12px"><a class="btn" href="#/campaigns">Back to campaigns</a></p>`;
  }
}

function renderCampaign(c, keepScroll = false) {
  const y = keepScroll ? window.scrollY : 0;
  const open = new Set(getOpen(c.id));
  const isOpen = (id) => open.has(id);
  const ruleCount = countConfiguredRules(c.rules);
  app.innerHTML = `
    <p style="margin:0 0 4px"><a href="#/campaigns" class="small">‹ Campaigns</a></p>
    <h1 style="overflow-wrap:anywhere;margin-bottom:4px">${esc(c.name)}</h1>
    <p class="small muted">${esc(c.category_label)}${c.topic ? " · " + esc(c.topic) : ""}${c.creator ? " · " + esc(c.creator) : ""}</p>
    <div class="badges" style="margin:-4px 0 14px">
      ${c.is_example ? `<span class="badge">Example · editable</span>` : ""}
      ${c.status === "paused" ? `<span class="badge warn">Paused</span>` : ""}
      <span class="badge">${c.project_count} project${c.project_count === 1 ? "" : "s"}</span>
      <span class="badge">${ruleCount} rule${ruleCount === 1 ? "" : "s"} set</span>
      ${c.open_unclear ? `<span class="badge warn">${c.open_unclear} unclear</span>` : ""}
    </div>
    ${sec("projects", "Projects", campaignProjectsHtml(c), { open: isOpen("projects"), badge: String((campaignProjects[c.id] || []).length) })}
    ${sec("details", "Details", detailsHtml(c), { open: isOpen("details") })}
    ${sec("sources", "Content sources", sourcesHtml(c), { open: isOpen("sources"), badge: String(c.sources.length) })}
    ${sec("brief", "Campaign brief", briefHtml(c), { open: isOpen("brief"), badge: c.brief.text || c.brief.file ? "added" : "empty", badgeClass: c.brief.text || c.brief.file ? "ok" : "warn" })}
    ${sec("rules", "Rules", rulesHtml(c, open), { open: isOpen("rules"), badge: `${ruleCount} set` })}
    ${sec("logo", "Logo & branding", logoHtml(c), { open: isOpen("logo"), badge: logoBadge(c).text, badgeClass: logoBadge(c).cls })}
    ${sec("guidelines", "Guidelines", guidelinesHtml(c), { open: isOpen("guidelines") })}
    ${sec("unclear", "Unclear instructions", unclearHtml(c), { open: isOpen("unclear"), badge: c.open_unclear ? `${c.open_unclear} open` : "none", badgeClass: c.open_unclear ? "warn" : "" })}
    ${sec("more", "Duplicate or delete", moreHtml(c), { open: isOpen("more") })}`;
  app.querySelectorAll("details[data-sec]").forEach((d) => d.addEventListener("toggle", () => rememberOpen(c.id)));
  bindDetails(c);
  bindSources(c);
  bindBrief(c);
  bindRules(c);
  bindLogo(c);
  bindGuidelines(c);
  bindUnclear(c);
  bindMore(c);
  if (keepScroll) window.scrollTo(0, y);
}

async function saveCampaign(c, patch, message) {
  try {
    const updated = await api("PATCH", `/api/campaigns/${c.id}`, patch);
    rememberOpen(c.id);
    renderCampaign(updated, true);
    toast(message || "Saved");
    return updated;
  } catch (e) {
    toast(friendlyError(e), true);
    highlightField(e.data && e.data.field);
    return null;
  }
}

const LOGO_FIELD_LABELS = {
  "logo_settings.logo_id": "Logo", "logo_settings.position": "Position",
  "logo_settings.x_pct": "Across (custom position)", "logo_settings.y_pct": "Down (custom position)",
  "logo_settings.width_pct": "Size", "logo_settings.opacity_pct": "Opacity", "logo_settings.margin_pct": "Edge margin",
  "logo_settings.timing.mode": "When it appears", "logo_settings.timing.seconds": "Seconds",
  "logo_settings.timing.start_s": "From (seconds)", "logo_settings.timing.end_s": "Until (seconds)",
};

// "rules.clip.min_seconds: must be a number" → "Shortest clip (seconds): must be a number"
function friendlyError(e) {
  const field = e.data && e.data.field;
  if (!field || !e.message.startsWith(field)) return e.message;
  if (LOGO_FIELD_LABELS[field]) return LOGO_FIELD_LABELS[field] + e.message.slice(field.length);
  const m = field.match(/^rules\.(\w+)\.(.+)$/);
  const el = m && app.querySelector(`[data-group="${m[1]}"] [data-path="${CSS.escape(m[2])}"]`);
  const label = el && el.querySelector(".field");
  return label ? label.textContent.trim() + e.message.slice(field.length) : e.message;
}

function highlightField(field) {
  if (!field) return;
  const m = field.match(/^rules\.(\w+)\.(.+)$/);
  if (!m) return;
  const el = app.querySelector(`[data-group="${m[1]}"] [data-path="${CSS.escape(m[2])}"]`);
  if (el) { el.classList.add("invalid"); el.scrollIntoView({ behavior: "smooth", block: "center" }); }
}

function countConfiguredRules(rules) {
  let n = 0;
  const walk = (v) => {
    if (v === null || v === "" || v === undefined) return;
    if (Array.isArray(v)) { n += v.length ? 1 : 0; return; }
    if (typeof v === "object") { Object.values(v).forEach(walk); return; }
    n += 1;
  };
  Object.entries(rules).forEach(([group, value]) => {
    if (group === "branding") { // severity always has a value; count it only with logos listed
      walk(value.logo_required); walk(value.prohibited_logos); return;
    }
    walk(value);
  });
  return n;
}

// projects in this campaign -------------------------------------------------------
function campaignProjectsHtml(c) {
  const list = campaignProjects[c.id] || [];
  return `
    <a class="btn primary block" href="#/new/${esc(c.id)}">New project in this campaign</a>
    ${list.map((p) => `
      <a class="src" href="#/p/${esc(p.id)}" style="text-decoration:none;color:inherit">
        <span class="src-main"><strong>${esc(p.name)}</strong>
          <span class="small muted">${p.has_video ? "✓ Video" : "No video yet"} · ${esc(fmtDate(p.created_at))}</span></span>
        <span aria-hidden="true">›</span>
      </a>`).join("") || `<p class="small muted" style="margin:0">No projects in this campaign yet.</p>`}`;
}

// details ------------------------------------------------------------------
function detailsHtml(c) {
  return `
    <div><label class="field" for="d-name">Name</label>
      <input id="d-name" type="text" maxlength="120" value="${esc(c.name)}"></div>
    <div><label class="field" for="d-cat">Category</label><select id="d-cat">${categoryOptions(c.category)}</select></div>
    <div><label class="field" for="d-topic">Topic or game</label>
      <input id="d-topic" type="text" maxlength="80" value="${esc(c.topic)}"></div>
    <div><label class="field" for="d-creator">Creator or brand</label>
      <input id="d-creator" type="text" maxlength="120" value="${esc(c.creator)}"></div>
    <div><label class="field" for="d-status">Status</label>
      <select id="d-status"><option value="active"${c.status === "active" ? " selected" : ""}>Active</option>
      <option value="paused"${c.status === "paused" ? " selected" : ""}>Paused</option></select></div>
    <button type="button" class="btn primary" id="save-details">Save details</button>`;
}
function bindDetails(c) {
  document.getElementById("save-details").addEventListener("click", () => saveCampaign(c, {
    name: document.getElementById("d-name").value,
    category: document.getElementById("d-cat").value,
    topic: document.getElementById("d-topic").value,
    creator: document.getElementById("d-creator").value,
    status: document.getElementById("d-status").value,
  }, "Details saved"));
}

// sources ------------------------------------------------------------------
function sourcesHtml(c) {
  return `
    <p class="small muted" style="margin:0">Where this campaign's content is allowed to come from: YouTube channels or videos,
      Google Drive, Dropbox or a website. Links are saved as references; nothing is downloaded here.</p>
    ${c.sources.length ? c.sources.map((s) => `
      <div class="src">
        <div class="src-main">
          <strong>${esc(s.label || SOURCE_TYPE_LABELS[s.type])}</strong>
          <span class="badge">${esc(SOURCE_TYPE_LABELS[s.type] || s.type)}</span>
          ${s.title ? `<div class="small">${esc(s.title)}</div>` : ""}
          <a class="small" href="${esc(s.url)}" target="_blank" rel="noopener noreferrer" style="overflow-wrap:anywhere">${esc(s.url)}</a>
          ${s.check && s.check.details ? `<div class="small muted">${esc(s.check.details)}</div>` : ""}
        </div>
        <button type="button" class="btn small danger" data-rm-source="${esc(s.id)}" aria-label="Remove ${esc(s.label || s.url)}">Remove</button>
      </div>`).join("") : `<p class="small muted" style="margin:0">No sources yet.</p>`}
    <div>
      <label class="field" for="src-url">Add a source link</label>
      <input id="src-url" type="url" inputmode="url" autocomplete="off" autocapitalize="off" autocorrect="off"
        spellcheck="false" placeholder="https://www.youtube.com/@channel">
      <input id="src-label" type="text" maxlength="120" placeholder="Label (optional)" style="margin-top:8px">
      <button type="button" class="btn small primary" id="add-source" style="margin-top:8px">Add source</button>
    </div>`;
}
function bindSources(c) {
  app.querySelectorAll("[data-rm-source]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm("Remove this source from the campaign?")) return;
    try {
      rememberOpen(c.id);
      renderCampaign(await api("DELETE", `/api/campaigns/${c.id}/sources/${b.dataset.rmSource}`), true);
      toast("Source removed");
    } catch (e) { toast(e.message, true); }
  }));
  const add = document.getElementById("add-source");
  const url = document.getElementById("src-url");
  const go = async () => {
    if (!url.value.trim()) { toast("Paste a link first.", true); return; }
    add.disabled = true;
    add.textContent = "Checking…";
    try {
      const updated = await api("POST", `/api/campaigns/${c.id}/sources`,
        { url: url.value.trim(), label: document.getElementById("src-label").value });
      rememberOpen(c.id);
      renderCampaign(updated, true);
      toast("Source added");
    } catch (e) {
      toast(e.message, true);
      add.disabled = false;
      add.textContent = "Add source";
    }
  };
  add.addEventListener("click", go);
  url.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); go(); } });
}

// brief ----------------------------------------------------------------------
function briefHtml(c) {
  const f = c.brief.file;
  return `
    <div><label class="field" for="b-text">Brief text</label>
      <textarea id="b-text" maxlength="50000" placeholder="Paste the complete campaign brief here.">${esc(c.brief.text)}</textarea>
      <div class="row" style="margin-top:8px"><button type="button" class="btn small" id="save-brief-text">Save text</button></div></div>
    ${f ? `
      <div class="file-pill">
        <span class="small"><strong>${esc(f.original_name)}</strong><br><span class="muted">${fmtBytes(f.size)}</span></span>
        <span class="row">
          <a class="btn small" href="/api/campaigns/${esc(c.id)}/brief-file?t=${Math.round(f.uploaded_at * 1000)}" target="_blank" rel="noopener">Open</a>
          <button type="button" class="btn small danger" id="rm-cbrief">Remove</button>
        </span>
      </div>` : ""}
    <label class="btn block">${f ? "Replace brief file" : "Attach brief file (PDF, image or text)"}
      <input type="file" accept="${BRIEF_ACCEPT}" class="visually-hidden" id="cbrief-file"></label>
    <div class="stack">
      <button type="button" class="btn primary block" id="find-rules">Find rules in brief</button>
      <p class="small muted" style="margin:0">Suggestions only: nothing changes until you tap <strong>Add</strong> on each one.</p>
      <div id="suggestions" class="stack"></div>
    </div>`;
}
function bindBrief(c) {
  document.getElementById("save-brief-text").addEventListener("click", () =>
    saveCampaign(c, { brief: { text: document.getElementById("b-text").value } }, "Brief saved"));
  const rm = document.getElementById("rm-cbrief");
  if (rm) rm.addEventListener("click", async () => {
    if (!confirm("Remove the attached brief file?")) return;
    try {
      rememberOpen(c.id);
      renderCampaign(await api("DELETE", `/api/campaigns/${c.id}/brief-file`), true);
    } catch (e) { toast(e.message, true); }
  });
  const input = document.getElementById("cbrief-file");
  input.addEventListener("change", async () => {
    const file = input.files && input.files[0];
    if (!file) return;
    if (file.size > 50 * 1024 * 1024) { toast("Brief files can be up to 50 MB.", true); return; }
    toast("Uploading brief file…");
    try {
      const res = await fetch(`/api/campaigns/${c.id}/brief-file?filename=${encodeURIComponent(file.name)}`, {
        method: "PUT", body: file, credentials: "same-origin",
        headers: { "Content-Type": "application/octet-stream" },
      });
      let data = null;
      try { data = await res.json(); } catch { data = null; }
      if (!res.ok || !data) throw new Error((data && data.error) || `Upload failed (HTTP ${res.status}).`);
      rememberOpen(c.id);
      renderCampaign(data, true);
      toast("Brief file attached ✓");
    } catch (e) { toast(e.message, true); }
  });
  document.getElementById("find-rules").addEventListener("click", () => showSuggestions(c));
}

async function showSuggestions(c) {
  const out = document.getElementById("suggestions");
  const textBox = document.getElementById("b-text");
  if (textBox.value !== (c.brief.text || "")) {
    toast("Save the brief text first, then find rules.", true);
    return;
  }
  out.innerHTML = `<p class="small muted" style="margin:0">Reading the brief…</p>`;
  let res;
  try { res = await api("POST", `/api/campaigns/${c.id}/brief/suggestions`, {}); }
  catch (e) { out.innerHTML = `<div class="notice err">${esc(e.message)}</div>`; return; }
  const parts = [];
  if (res.note) parts.push(`<div class="notice warn">${esc(res.note)}</div>`);
  if (res.empty) parts.push(`<p class="small muted" style="margin:0">Paste the brief text above first.</p>`);
  else if (!res.suggestions.length && !res.unclear.length) parts.push(`<p class="small muted" style="margin:0">No rules were recognised. Add them by hand under <strong>Rules</strong>.</p>`);
  res.unclear.forEach((u, i) => parts.push(`
    <div class="sugg unclear">
      <div><strong>Unclear:</strong> ${esc(u.text)}</div>
      ${u.already ? `<span class="badge">Already listed</span>` : `<button type="button" class="btn small" data-unclear="${i}">Add to unclear list</button>`}
    </div>`));
  res.suggestions.forEach((s, i) => parts.push(`
    <div class="sugg${s.conflict ? " conflict" : ""}">
      <div class="stack" style="gap:2px">
        <strong>${esc(s.label)}</strong>
        <span class="small muted">From the brief: “${esc(s.evidence)}”</span>
        ${s.conflict ? `<span class="small" style="color:var(--warn)">The brief seems to say different things about this. Check before adding.</span>` : ""}
      </div>
      ${s.already ? `<span class="badge ok">✓ In rules</span>` : `<button type="button" class="btn small primary" data-sugg="${i}">Add</button>`}
    </div>`));
  out.innerHTML = parts.join("");
  out.querySelectorAll("[data-sugg]").forEach((b) => b.addEventListener("click", async () => {
    const s = res.suggestions[+b.dataset.sugg];
    b.disabled = true;
    try {
      const updated = await api("POST", `/api/campaigns/${c.id}/rules/apply`,
        { section: s.section, field: s.field, op: s.op, value: s.value });
      Object.assign(c, updated);
      b.outerHTML = `<span class="badge ok">✓ Added</span>`;
    } catch (e) { toast(e.message, true); b.disabled = false; }
  }));
  out.querySelectorAll("[data-unclear]").forEach((b) => b.addEventListener("click", async () => {
    const u = res.unclear[+b.dataset.unclear];
    b.disabled = true;
    try {
      const updated = await api("POST", `/api/campaigns/${c.id}/rules/apply`,
        { section: "unclear", field: "", op: "add", value: u.text });
      Object.assign(c, updated);
      b.outerHTML = `<span class="badge ok">✓ Added</span>`;
    } catch (e) { toast(e.message, true); b.disabled = false; }
  }));
  const refresh = document.createElement("button");
  refresh.className = "btn small";
  refresh.type = "button";
  refresh.textContent = "Done: show updated campaign";
  refresh.addEventListener("click", () => { rememberOpen(c.id); loadCampaign(c.id); });
  out.appendChild(refresh);
}

// rules ----------------------------------------------------------------------
function fieldHtml(f, value, path) {
  const id = `f-${path.replace(/\W/g, "-")}-${Math.random().toString(36).slice(2, 7)}`;
  const attrs = `data-path="${esc(path)}" data-t="${f.t}"`;
  const label = `<label class="field" for="${id}">${esc(f.label)}</label>`;
  if (f.t === "group") {
    return `<fieldset class="fgroup"><legend>${esc(f.label)}</legend>
      ${f.fields.map((sub) => fieldHtml(sub, value ? value[sub.k] : null, `${path}.${sub.k}`)).join("")}</fieldset>`;
  }
  if (f.t === "text") return `<div class="fld" ${attrs}>${label}<input id="${id}" type="text" value="${esc(value || "")}" placeholder="${esc(f.ph || "")}" autocomplete="off"></div>`;
  if (f.t === "textarea") return `<div class="fld" ${attrs}>${label}<textarea id="${id}" class="short">${esc(value || "")}</textarea></div>`;
  if (f.t === "date") return `<div class="fld" ${attrs}>${label}<input id="${id}" type="date" value="${esc(value || "")}"></div>`;
  if (f.t === "num" || f.t === "int") return `<div class="fld" ${attrs}>${label}<input id="${id}" type="number" inputmode="decimal" step="${f.step || (f.t === "int" ? "1" : "any")}" value="${value == null ? "" : esc(value)}" placeholder="Not set"></div>`;
  if (f.t === "tri") return `<div class="fld" ${attrs}>${label}<select id="${id}">
      <option value=""${value == null ? " selected" : ""}>Not set (not checked)</option>
      <option value="true"${value === true ? " selected" : ""}>Yes</option>
      <option value="false"${value === false ? " selected" : ""}>No</option></select></div>`;
  if (f.t === "select") return `<div class="fld" ${attrs}>${label}<select id="${id}">${f.options.map(([v, l]) =>
      `<option value="${v == null ? "" : esc(v)}"${(value ?? null) === v ? " selected" : ""}>${esc(l)}</option>`).join("")}</select></div>`;
  if (f.t === "multi") return `<div class="fld" ${attrs}><span class="field">${esc(f.label)}</span><div class="chips">${f.options.map(([v, l]) =>
      `<label class="chip"><input type="checkbox" value="${esc(v)}"${(value || []).includes(v) ? " checked" : ""}><span>${esc(l)}</span></label>`).join("")}</div></div>`;
  if (f.t === "list") return `<div class="fld" ${attrs}>${label}
      <div class="tags">${(value || []).map((v) => `<span class="tag" data-v="${esc(v)}">${esc(v)}<button type="button" aria-label="Remove ${esc(v)}">×</button></span>`).join("")}</div>
      <div class="row tag-add"><input id="${id}" type="text" placeholder="${esc(f.ph || "Add an item")}" autocomplete="off"><button type="button" class="btn small">Add</button></div></div>`;
  if (f.t === "formula") {
    const v = value || null;
    const nums = v ? v.numerator : ["likes", "comments", "shares", "saves"];
    return `<div class="fld" ${attrs}>${label}
      <select id="${id}" data-role="mode">
        <option value=""${v ? "" : " selected"}>Not specified by the campaign (default shown, you confirm it)</option>
        <option value="custom"${v ? " selected" : ""}>Specified by the campaign</option></select>
      <div class="formula" ${v ? "" : "hidden"}>
        <span class="small muted">Engagement rate = (</span>
        <div class="chips">${["likes", "comments", "shares", "saves"].map((n) =>
          `<label class="chip"><input type="checkbox" value="${n}"${nums.includes(n) ? " checked" : ""}><span>${n}</span></label>`).join("")}</div>
        <span class="small muted">) ÷</span>
        <select data-role="denominator">${["views", "followers", "reach"].map((d) =>
          `<option value="${d}"${v && v.denominator === d ? " selected" : ""}>${d}</option>`).join("")}</select>
        <span class="small muted">× 100</span>
        <input type="text" data-role="note" maxlength="300" placeholder="Where the brief says this (optional)" value="${esc(v ? v.note : "")}">
      </div>
      <p class="small muted" style="margin:6px 0 0">Default if not specified: (likes + comments + shares + saves) ÷ views × 100.</p></div>`;
  }
  return "";
}

function readField(el) {
  const t = el.dataset.t;
  if (t === "text" || t === "textarea") return el.querySelector("input,textarea").value;
  if (t === "date") return el.querySelector("input").value || null;
  if (t === "num" || t === "int") {
    const raw = el.querySelector("input").value.trim();
    return raw === "" ? null : Number(raw);
  }
  if (t === "tri") { const v = el.querySelector("select").value; return v === "" ? null : v === "true"; }
  if (t === "select") { const v = el.querySelector("select").value; return v === "" ? null : v; }
  if (t === "multi") return [...el.querySelectorAll("input:checked")].map((i) => i.value);
  if (t === "list") return [...el.querySelectorAll(".tag")].map((s) => s.dataset.v);
  if (t === "formula") {
    if (el.querySelector("[data-role=mode]").value !== "custom") return null;
    return {
      numerator: [...el.querySelectorAll(".formula input[type=checkbox]:checked")].map((i) => i.value),
      denominator: el.querySelector("[data-role=denominator]").value,
      note: el.querySelector("[data-role=note]").value,
    };
  }
  return null;
}

function rulesHtml(c, open) {
  return `<p class="small muted" style="margin:0">Only what's set here is checked for this campaign.
      “Not set” means not checked. Rules never come from other campaigns.</p>
    ${RULE_GROUPS.map((g) => `
      <details class="sub" data-sec="rules-${g.key}"${open.has(`rules-${g.key}`) ? " open" : ""}>
        <summary>${esc(g.title)}</summary>
        <div class="stack" data-group="${g.key}">
          ${g.note ? `<p class="small muted" style="margin:0">${esc(g.note)}</p>` : ""}
          ${g.fields.map((f) => fieldHtml(f, c.rules[g.key][f.k], f.k)).join("")}
          <button type="button" class="btn primary" data-save-group="${g.key}">Save ${esc(g.title.toLowerCase())} rules</button>
        </div>
      </details>`).join("")}`;
}

function bindRules(c) {
  app.querySelectorAll('.fld[data-t="list"]').forEach((el) => {
    const input = el.querySelector(".tag-add input");
    const addBtn = el.querySelector(".tag-add button");
    const tags = el.querySelector(".tags");
    const add = () => {
      const v = input.value.trim();
      if (!v) return;
      if ([...tags.querySelectorAll(".tag")].some((t) => t.dataset.v.toLowerCase() === v.toLowerCase())) { input.value = ""; return; }
      tags.insertAdjacentHTML("beforeend", `<span class="tag" data-v="${esc(v)}">${esc(v)}<button type="button" aria-label="Remove ${esc(v)}">×</button></span>`);
      input.value = "";
    };
    addBtn.addEventListener("click", add);
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); add(); } });
    tags.addEventListener("click", (e) => { if (e.target.tagName === "BUTTON") e.target.parentElement.remove(); });
  });
  app.querySelectorAll('.fld[data-t="formula"] [data-role=mode]').forEach((sel) => sel.addEventListener("change", () => {
    sel.parentElement.querySelector(".formula").hidden = sel.value !== "custom";
  }));
  app.querySelectorAll("[data-save-group]").forEach((b) => b.addEventListener("click", () => {
    const group = b.dataset.saveGroup;
    const container = app.querySelector(`[data-group="${group}"]`);
    // An item typed but not yet added with "Add" is added automatically.
    container.querySelectorAll('.fld[data-t="list"] .tag-add button').forEach((btn) => btn.click());
    const value = {};
    container.querySelectorAll(".fld[data-path]").forEach((el) => setPath(value, el.dataset.path, readField(el)));
    const title = RULE_GROUPS.find((g) => g.key === group).title;
    saveCampaign(c, { rules: { [group]: value } }, `${title} rules saved`);
  }));
}

// logo & branding --------------------------------------------------------------
const LOGO_POSITIONS = [["top_left", "Top left"], ["top_right", "Top right"],
  ["bottom_left", "Bottom left"], ["bottom_right", "Bottom right"]];
const LOGO_ACCEPT = "image/png,image/jpeg,image/webp,.png,.jpg,.jpeg,.webp";

function normLogoSettings(s) {
  const d = { logo_id: null, position: "top_right", x_pct: null, y_pct: null, width_pct: 15,
    opacity_pct: 100, margin_pct: 3, timing: { mode: "always", seconds: null, start_s: null, end_s: null } };
  const out = { ...d, ...(s || {}) };
  out.timing = { ...d.timing, ...((s && s.timing) || {}) };
  if (!["always", "first", "last", "range"].includes(out.timing.mode)) out.timing.mode = "always";
  return out;
}

function logoBadge(c) {
  const active = c.logos.find((l) => l.id === (c.logo_settings || {}).logo_id);
  if (active) return { text: "set up", cls: "ok" };
  if (c.rules.branding.logo_required === true) return { text: "required", cls: "warn" };
  return { text: c.logos.length ? "none selected" : "none", cls: "" };
}

function timingText(t) {
  if (t.mode === "first") return t.seconds ? `Shown for the first ${t.seconds} s` : "Shown at the start (set seconds)";
  if (t.mode === "last") return t.seconds ? `Shown for the last ${t.seconds} s` : "Shown at the end (set seconds)";
  if (t.mode === "range") return t.start_s != null && t.end_s != null ? `Shown from ${t.start_s} s to ${t.end_s} s` : "Shown between two times (set them)";
  return "Shown for the whole clip";
}

function logoHtml(c) {
  const s = normLogoSettings(c.logo_settings);
  const active = c.logos.find((l) => l.id === s.logo_id);
  const required = c.rules.branding.logo_required === true;
  return `
    <p class="small muted" style="margin:0">Upload the logo this campaign asks you to show in clips. A PNG with a
      transparent background works best. This saves the logo and how to place it; it's added to the clips
      in the rendering phase.</p>
    ${required ? `<div class="notice ${active ? "ok" : "err"}">This campaign requires its logo in clips.${active ? "" : " Upload one and choose it below."}</div>` : ""}
    ${c.rules.branding.prohibited_logos.length ? `<div class="notice warn">Must <strong>not</strong> appear in clips: ${c.rules.branding.prohibited_logos.map(esc).join(", ")}.</div>` : ""}
    ${c.logos.map((l) => `
      <div class="logo-item${l.id === s.logo_id ? " active" : ""}">
        <div class="checker"><img src="/api/campaigns/${esc(c.id)}/logos/${esc(l.id)}" alt="${esc(l.original_name)}"></div>
        <div class="logo-meta">
          <strong>${esc(l.original_name)}</strong>
          <span class="small muted">${l.width}×${l.height} px · ${fmtBytes(l.size)}</span>
          ${l.has_alpha ? `<span class="small ok-text">✓ Transparent background</span>`
            : `<span class="small warn-text">No transparent background: it will show as a solid rectangle.</span>`}
          <div class="row">
            ${l.id === s.logo_id ? `<span class="badge ok">In use</span>` : `<button type="button" class="btn small" data-use-logo="${esc(l.id)}">Use this logo</button>`}
            <button type="button" class="btn small danger" data-rm-logo="${esc(l.id)}">Remove</button>
          </div>
        </div>
      </div>`).join("")}
    <label class="btn block${c.logos.length ? "" : " primary"}">${c.logos.length ? "Upload another logo" : "Upload logo (PNG, JPG or WEBP)"}
      <input type="file" accept="${LOGO_ACCEPT}" class="visually-hidden" id="logo-file"></label>
    ${active ? logoEditorHtml(c, s, active) : (c.logos.length ? `<p class="small muted" style="margin:0">Choose <strong>Use this logo</strong> to set its position.</p>` : "")}`;
}

function logoEditorHtml(c, s, active) {
  const t = s.timing;
  const custom = s.position === "custom";
  const slider = (id, label, min, max, step, value, unit) => `
    <div class="slider">
      <div class="row spread"><label class="field" for="${id}" style="margin:0">${label}</label><span class="small muted" data-out="${id}">${value}${unit}</span></div>
      <input type="range" id="${id}" min="${min}" max="${max}" step="${step}" value="${value}" data-unit="${unit}">
    </div>`;
  return `
    <div class="logo-editor">
      <div class="preview-wrap">
        <div class="frame9x16" id="lp-frame" aria-label="Preview of a 9:16 clip">
          <div class="lp-scene"></div>
          ${previewVideoHtml(c)}
          <div class="lp-caption">Captions sit around here</div>
          <img id="lp-logo" src="/api/campaigns/${esc(c.id)}/logos/${esc(active.id)}" alt="" data-ratio="${active.height / active.width}">
        </div>
        <div class="small muted center" id="lp-timing">${esc(timingText(t))}</div>
        <div class="small muted center">Preview only · 9:16 frame${(campaignProjects[c.id] || []).some((p) => p.has_video) ? " · background from one of this campaign's videos (cropped)" : ""}</div>
      </div>
      <div class="stack">
        <div>
          <span class="field">Position</span>
          <div class="pos-grid" role="radiogroup" aria-label="Logo position">
            ${LOGO_POSITIONS.map(([k, l]) => `<button type="button" class="btn small" role="radio" data-pos="${k}" aria-checked="${s.position === k}">${l}</button>`).join("")}
            <button type="button" class="btn small wide" role="radio" data-pos="custom" aria-checked="${custom}">Custom position</button>
          </div>
        </div>
        <div id="lp-custom" class="stack" ${custom ? "" : "hidden"}>
          ${slider("lp-x", "Across (centre)", 0, 100, 1, s.x_pct ?? 50, "%")}
          ${slider("lp-y", "Down (centre)", 0, 100, 1, s.y_pct ?? 15, "%")}
        </div>
        ${slider("lp-w", "Size (width of frame)", 3, 50, 1, s.width_pct, "%")}
        ${slider("lp-o", "Opacity", 10, 100, 5, s.opacity_pct, "%")}
        ${slider("lp-m", "Edge margin", 0, 20, 1, s.margin_pct, "%")}
        <div>
          <label class="field" for="lp-mode">When it appears</label>
          <select id="lp-mode">
            <option value="always"${t.mode === "always" ? " selected" : ""}>Whole clip</option>
            <option value="first"${t.mode === "first" ? " selected" : ""}>First few seconds</option>
            <option value="last"${t.mode === "last" ? " selected" : ""}>Last few seconds</option>
            <option value="range"${t.mode === "range" ? " selected" : ""}>Between two times</option>
          </select>
          <div class="row" id="lp-secs-row" style="margin-top:8px" ${["first", "last"].includes(t.mode) ? "" : "hidden"}>
            <label class="small" for="lp-secs">Seconds</label><input type="number" id="lp-secs" inputmode="decimal" min="0.5" step="0.5" value="${t.seconds ?? ""}" style="flex:1">
          </div>
          <div class="row" id="lp-range-row" style="margin-top:8px" ${t.mode === "range" ? "" : "hidden"}>
            <label class="small" for="lp-start">From</label><input type="number" id="lp-start" inputmode="decimal" min="0" step="0.5" value="${t.start_s ?? ""}" style="flex:1">
            <label class="small" for="lp-end">until</label><input type="number" id="lp-end" inputmode="decimal" min="0" step="0.5" value="${t.end_s ?? ""}" style="flex:1">
            <span class="small muted">seconds</span>
          </div>
        </div>
        <div class="row">
          <button type="button" class="btn primary" id="lp-save">Save logo settings</button>
          <span class="small muted" id="lp-dirty"></span>
        </div>
      </div>
    </div>`;
}

function previewVideoHtml(c) {
  const withVideo = (campaignProjects[c.id] || []).filter((p) => p.has_video && p.video)
    .sort((x, y) => y.video.uploaded_at - x.video.uploaded_at)[0];
  if (!withVideo) return "";
  const t = Math.round(withVideo.video.uploaded_at * 1000);
  // #t=1 asks the browser to show a frame from 1 s in. Some phones only show it after a tap.
  return `<video class="lp-bg" muted playsinline preload="metadata" aria-hidden="true" onerror="this.remove()"
    src="/api/projects/${esc(withVideo.id)}/video?t=${t}#t=1"></video>`;
}

function readLogoSettings(c) {
  const s = normLogoSettings(c.logo_settings);
  const checked = app.querySelector('[data-pos][aria-checked="true"]');
  const pos = checked ? checked.dataset.pos : s.position;
  const num = (id) => { const v = document.getElementById(id).value.trim(); return v === "" ? null : Number(v); };
  const mode = document.getElementById("lp-mode").value;
  return {
    logo_id: s.logo_id,
    position: pos,
    x_pct: pos === "custom" ? num("lp-x") : null,
    y_pct: pos === "custom" ? num("lp-y") : null,
    width_pct: num("lp-w"),
    opacity_pct: num("lp-o"),
    margin_pct: num("lp-m"),
    timing: {
      mode,
      seconds: ["first", "last"].includes(mode) ? num("lp-secs") : null,
      start_s: mode === "range" ? num("lp-start") : null,
      end_s: mode === "range" ? num("lp-end") : null,
    },
  };
}

function drawLogoPreview(settings) {
  const frame = document.getElementById("lp-frame");
  const img = document.getElementById("lp-logo");
  if (!frame || !img) return;
  const W = frame.clientWidth, H = frame.clientHeight;
  const w = W * (settings.width_pct || 15) / 100;
  const h = w * Number(img.dataset.ratio || 1);
  const m = W * (settings.margin_pct || 0) / 100;
  let left, top;
  if (settings.position === "custom") {
    left = W * (settings.x_pct ?? 50) / 100 - w / 2;
    top = H * (settings.y_pct ?? 15) / 100 - h / 2;
  } else {
    left = settings.position.endsWith("left") ? m : W - w - m;
    top = settings.position.startsWith("top") ? m : H - h - m;
  }
  left = Math.max(0, Math.min(W - w, left));
  top = Math.max(0, Math.min(H - h, top));
  Object.assign(img.style, { width: `${w}px`, left: `${left}px`, top: `${top}px`,
    opacity: String((settings.opacity_pct || 100) / 100) });
  document.getElementById("lp-timing").textContent = timingText(settings.timing);
}

// One resize handler for the whole app; it only redraws when a logo editor is on screen.
let logoPreviewRedraw = null;
window.addEventListener("resize", () => {
  if (logoPreviewRedraw && document.getElementById("lp-frame")) logoPreviewRedraw();
});

function bindLogo(c) {
  logoPreviewRedraw = null;
  const input = document.getElementById("logo-file");
  input.addEventListener("change", async () => {
    const file = input.files && input.files[0];
    if (!file) return;
    if (/\.svg$/i.test(file.name)) { toast("SVG files can't be used as logos. Use a PNG, JPG or WEBP.", true); return; }
    if (file.size > 10 * 1024 * 1024) { toast("Logos can be up to 10 MB.", true); return; }
    toast("Uploading logo…");
    try {
      const res = await fetch(`/api/campaigns/${c.id}/logos?filename=${encodeURIComponent(file.name)}`, {
        method: "PUT", body: file, credentials: "same-origin", headers: { "Content-Type": "application/octet-stream" },
      });
      let data = null;
      try { data = await res.json(); } catch { data = null; }
      if (!res.ok || !data) throw new Error((data && data.error) || `Upload failed (HTTP ${res.status}).`);
      rememberOpen(c.id);
      renderCampaign(data, true);
      const added = data.logos[data.logos.length - 1];
      toast(added && !added.has_alpha ? "Logo added. Tip: a PNG with a transparent background looks better." : "Logo added ✓");
    } catch (e) { toast(e.message, true); }
  });
  app.querySelectorAll("[data-use-logo]").forEach((b) => b.addEventListener("click", () =>
    saveCampaign(c, { logo_settings: { ...normLogoSettings(c.logo_settings), logo_id: b.dataset.useLogo } }, "Logo selected")));
  app.querySelectorAll("[data-rm-logo]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm("Remove this logo from the campaign?")) return;
    try {
      rememberOpen(c.id);
      renderCampaign(await api("DELETE", `/api/campaigns/${c.id}/logos/${b.dataset.rmLogo}`), true);
      toast("Logo removed");
    } catch (e) { toast(e.message, true); }
  }));
  if (!document.getElementById("lp-frame")) return;

  const dirty = () => { document.getElementById("lp-dirty").textContent = "Not saved yet"; };
  const redraw = () => { if (document.getElementById("lp-frame")) drawLogoPreview(readLogoSettings(c)); };
  logoPreviewRedraw = redraw;
  app.querySelectorAll("[data-pos]").forEach((b) => b.addEventListener("click", () => {
    app.querySelectorAll("[data-pos]").forEach((x) => x.setAttribute("aria-checked", String(x === b)));
    document.getElementById("lp-custom").hidden = b.dataset.pos !== "custom";
    redraw(); dirty();
  }));
  app.querySelectorAll('.logo-editor input[type="range"]').forEach((r) => r.addEventListener("input", () => {
    app.querySelector(`[data-out="${r.id}"]`).textContent = r.value + r.dataset.unit;
    redraw(); dirty();
  }));
  const mode = document.getElementById("lp-mode");
  mode.addEventListener("change", () => {
    document.getElementById("lp-secs-row").hidden = !["first", "last"].includes(mode.value);
    document.getElementById("lp-range-row").hidden = mode.value !== "range";
    redraw(); dirty();
  });
  ["lp-secs", "lp-start", "lp-end"].forEach((id) => document.getElementById(id).addEventListener("input", () => { redraw(); dirty(); }));
  document.getElementById("lp-save").addEventListener("click", () =>
    saveCampaign(c, { logo_settings: readLogoSettings(c) }, "Logo settings saved"));
  const img = document.getElementById("lp-logo");
  if (img.complete) redraw(); else img.addEventListener("load", redraw);
  redraw();
}

// guidelines -----------------------------------------------------------------
function guidelinesHtml(c) {
  return `<p class="small muted" style="margin:0">Global guidelines apply as recommendations unless you change them here.
      <strong>Required</strong> ones become checks you confirm on each project.
      <a href="#/settings/guidelines">Edit global guidelines</a></p>
    ${c.effective_guidelines.map((g) => {
      const override = c.guidelines[g.id] || "inherit";
      return `<div class="gl">
        <div>${esc(g.text)}<div class="small muted">Now: ${esc(GUIDELINE_MODE_LABELS[g.mode])}${g.set_by === "global" ? " (global)" : ""}</div></div>
        <select data-guideline="${esc(g.id)}" aria-label="Setting for: ${esc(g.text)}">${Object.entries(GUIDELINE_MODE_LABELS).map(([k, l]) =>
          `<option value="${k}"${override === k ? " selected" : ""}>${esc(l)}</option>`).join("")}</select></div>`;
    }).join("")}
    <button type="button" class="btn primary" id="save-guidelines">Save guidelines for this campaign</button>`;
}
function bindGuidelines(c) {
  document.getElementById("save-guidelines").addEventListener("click", () => {
    const map = {};
    app.querySelectorAll("[data-guideline]").forEach((s) => { map[s.dataset.guideline] = s.value; });
    saveCampaign(c, { guidelines: map }, "Guidelines saved");
  });
}

// unclear --------------------------------------------------------------------
function unclearHtml(c) {
  return `<p class="small muted" style="margin:0">Instructions that are unclear or contradict each other. Open items show as a
      warning on this campaign's projects until you resolve them. The app never guesses a rule for them.</p>
    ${c.unclear.map((u, i) => `
      <div class="uc${u.status === "resolved" ? " resolved" : ""}" data-uc="${i}">
        <div>${esc(u.text)} <span class="badge${u.status === "open" ? " warn" : " ok"}">${u.status === "open" ? "Open" : "Resolved"}</span></div>
        <input type="text" data-role="note" maxlength="1000" placeholder="Your note or decision (optional)" value="${esc(u.note)}">
        <div class="row">
          <button type="button" class="btn small" data-role="toggle">${u.status === "open" ? "Mark resolved" : "Reopen"}</button>
          <button type="button" class="btn small danger" data-role="delete">Delete</button>
        </div>
      </div>`).join("") || `<p class="small muted" style="margin:0">Nothing unclear.</p>`}
    <div class="row"><input type="text" id="uc-new" maxlength="1000" placeholder="Add an unclear instruction" style="flex:1">
      <button type="button" class="btn small" id="uc-add">Add</button></div>
    ${c.unclear.length ? `<button type="button" class="btn primary" id="uc-save">Save notes</button>` : ""}`;
}
function bindUnclear(c) {
  const collect = () => c.unclear.map((u, i) => {
    const box = app.querySelector(`[data-uc="${i}"]`);
    return { ...u, note: box ? box.querySelector("[data-role=note]").value : u.note };
  });
  app.querySelectorAll("[data-uc]").forEach((box) => {
    const i = +box.dataset.uc;
    box.querySelector("[data-role=toggle]").addEventListener("click", () => {
      const items = collect();
      items[i].status = items[i].status === "open" ? "resolved" : "open";
      saveCampaign(c, { unclear: items }, items[i].status === "resolved" ? "Marked resolved" : "Reopened");
    });
    box.querySelector("[data-role=delete]").addEventListener("click", () => {
      if (!confirm("Delete this unclear item?")) return;
      saveCampaign(c, { unclear: collect().filter((_, j) => j !== i) }, "Deleted");
    });
  });
  const addText = document.getElementById("uc-new");
  const add = () => {
    if (!addText.value.trim()) return;
    saveCampaign(c, { unclear: [...collect(), { text: addText.value, origin: "user", status: "open" }] }, "Added");
  };
  document.getElementById("uc-add").addEventListener("click", add);
  addText.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); add(); } });
  const save = document.getElementById("uc-save");
  if (save) save.addEventListener("click", () => saveCampaign(c, { unclear: collect() }, "Notes saved"));
}

// duplicate / delete ---------------------------------------------------------
function moreHtml(c) {
  return `
    <div><strong>Duplicate</strong>
      <p class="small muted" style="margin:4px 0 8px">Makes an independent copy with the same rules. Changing one never changes the other.</p>
      <button type="button" class="btn" id="dup">Duplicate campaign</button></div>
    <div><strong>Delete</strong>
      <p class="small muted" style="margin:4px 0 8px">Moves it to Recently deleted, where you can restore it for 30 days.
        Its ${c.project_count} project${c.project_count === 1 ? "" : "s"} and their videos are kept and become Unassigned.</p>
      <button type="button" class="btn danger" id="del">Delete campaign</button></div>`;
}
function bindMore(c) {
  document.getElementById("dup").addEventListener("click", async () => {
    if (!confirm(`Make a copy of "${c.name}" with all its rules?`)) return;
    const copyLogos = c.logos.length > 0 &&
      confirm(`Also copy its ${c.logos.length} logo${c.logos.length === 1 ? "" : "s"}? (Cancel = copy without logos)`);
    try {
      const copy = await api("POST", `/api/campaigns/${c.id}/duplicate`, { copy_logos: copyLogos });
      toast("Copy created");
      location.hash = `#/c/${copy.id}`;
    } catch (e) { toast(e.message, true); }
  });
  document.getElementById("del").addEventListener("click", async () => {
    if (!confirm(`Delete "${c.name}"? You can restore it from Recently deleted for 30 days. Projects are kept.`)) return;
    try {
      const r = await api("DELETE", `/api/campaigns/${c.id}`);
      toast(`Moved to Recently deleted${r.unassigned_projects ? ` · ${r.unassigned_projects} project(s) now Unassigned` : ""}`);
      location.hash = "#/campaigns";
    } catch (e) { toast(e.message, true); }
  });
}

// ------------------------------------------------------------------ settings

async function renderSettings() {
  let trash = 0;
  const here = location.hash;
  try { trash = (await api("GET", "/api/campaigns-trash")).campaigns.length; } catch { /* shown as 0 */ }
  if (stale(here)) return;  // the user has moved to another screen meanwhile
  app.innerHTML = `
    <h1>Settings</h1>
    <a class="card project" href="#/settings/guidelines">
      <div class="name">Global clipper guidelines</div>
      <div class="small muted">General advice that campaigns can make required, recommended or off.</div>
    </a>
    <a class="card project" href="#/trash">
      <div class="name">Recently deleted</div>
      <div class="small muted">${trash} campaign${trash === 1 ? "" : "s"} you can restore.</div>
    </a>
    <div class="card stack">
      <div class="name" style="font-weight:700">Backups</div>
      <p class="small muted" style="margin:0">In the Codespaces terminal run <code>bash scripts/backup.sh</code> to make a full,
        verified backup (videos included). <code>bash scripts/update.sh</code> makes one automatically before updating.</p>
    </div>
    <p class="small muted center">Clipping Studio ${esc(APP_VERSION)}</p>`;
}

async function renderGuidelinesPage() {
  app.innerHTML = `<p class="muted center pad">Loading…</p>`;
  let items;
  const here = location.hash;
  try { items = (await api("GET", "/api/guidelines")).items; if (stale(here)) return; }
  catch (e) { app.innerHTML = `<div class="notice err">${esc(e.message)}</div>`; return; }
  const draw = () => {
    app.innerHTML = `
      <p style="margin:0 0 4px"><a href="#/settings" class="small">‹ Settings</a></p>
      <h1>Global guidelines</h1>
      <p class="small muted">General clipper advice. Switched on means <strong>recommended</strong> for every campaign;
        each campaign can make a guideline required or turn it off. They are never mandatory unless a campaign says so.</p>
      <div class="card stack">
        ${items.map((g, i) => `
          <div class="gle" data-i="${i}">
            <textarea class="short" maxlength="300" aria-label="Guideline text">${esc(g.text)}</textarea>
            <div class="row spread">
              <label class="row small"><input type="checkbox"${g.enabled ? " checked" : ""}> Switched on</label>
              <button type="button" class="btn small danger" data-del="${i}">Delete</button>
            </div>
          </div>`).join("") || `<p class="small muted">No guidelines.</p>`}
        <div class="row"><input type="text" id="gl-new" maxlength="300" placeholder="Add a guideline" style="flex:1">
          <button type="button" class="btn small" id="gl-add">Add</button></div>
        <button type="button" class="btn primary" id="gl-save">Save guidelines</button>
      </div>`;
    const collect = () => items.map((g, i) => {
      const box = app.querySelector(`.gle[data-i="${i}"]`);
      return { id: g.id, text: box.querySelector("textarea").value, enabled: box.querySelector("input").checked };
    });
    app.querySelectorAll("[data-del]").forEach((b) => b.addEventListener("click", () => {
      if (!confirm("Delete this guideline? Campaign settings for it are ignored afterwards.")) return;
      items = collect().filter((_, j) => j !== +b.dataset.del);
      draw();
    }));
    document.getElementById("gl-add").addEventListener("click", () => {
      const t = document.getElementById("gl-new").value.trim();
      if (!t) return;
      items = [...collect(), { text: t, enabled: true }];
      draw();
    });
    document.getElementById("gl-save").addEventListener("click", async () => {
      try {
        items = (await api("PUT", "/api/guidelines", { items: collect() })).items;
        draw();
        toast("Guidelines saved");
      } catch (e) { toast(e.message, true); }
    });
  };
  draw();
}

async function renderTrash() {
  app.innerHTML = `<p class="muted center pad">Loading…</p>`;
  let data;
  const here = location.hash;
  try { data = await api("GET", "/api/campaigns-trash"); if (stale(here)) return; }
  catch (e) { app.innerHTML = `<div class="notice err">${esc(e.message)}</div>`; return; }
  app.innerHTML = `
    <p style="margin:0 0 4px"><a href="#/settings" class="small">‹ Settings</a></p>
    <h1>Recently deleted</h1>
    <p class="small muted">Deleted campaigns stay here for ${data.days} days, then they're removed after a backup.
      Projects and videos are never removed by this.</p>
    ${data.campaigns.map((c) => `
      <div class="card stack">
        <div><div class="name" style="font-weight:700">${esc(c.name)}</div>
          <div class="small muted">${esc(c.category_label)} · deleted ${esc(fmtDate(c.deleted_at))} · restorable until ${esc(fmtDate(c.restorable_until))}</div></div>
        <button type="button" class="btn primary" data-restore="${esc(c.id)}">Restore</button>
      </div>`).join("") || `<div class="card center"><p class="muted" style="margin:0">Nothing here.</p></div>`}`;
  app.querySelectorAll("[data-restore]").forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    try {
      const c = await api("POST", `/api/campaigns-trash/${b.dataset.restore}/restore`);
      toast(`Restored${c.relinked_projects ? ` · ${c.relinked_projects} project(s) re-linked` : ""}`);
      location.hash = `#/c/${c.id}`;
    } catch (e) { toast(e.message, true); b.disabled = false; }
  }));
}

// ================================================================== projects ↔ campaigns (milestone 4)
// Every hint and number below comes from THIS project's own campaign only (p.campaign).

const CAPTION_PLATFORMS = [["tiktok", "TikTok"], ["instagram", "Instagram"], ["youtube", "YouTube"]];
const POST_PLATFORMS = Object.entries(PLATFORM_LABELS);
const DEFAULT_FORMULA = { numerator: ["likes", "comments", "shares", "saves"], denominator: "views" };

function campaignCardHtml(p) {
  const c = p.campaign;
  const options = projectCampaigns.map((x) =>
    `<option value="${esc(x.id)}"${x.id === p.campaign_id ? " selected" : ""}>${esc(x.name)}</option>`).join("");
  let summary;
  if (c) {
    summary = `<div><a href="#/c/${esc(c.id)}"><strong>${esc(c.name)}</strong></a>
      <div class="small muted">${esc(c.category_label)}${c.topic ? " · " + esc(c.topic) : ""} · this project follows this campaign's rules only</div></div>`;
  } else if (p.former_campaign_name) {
    summary = `<div class="notice warn">This project was in “${esc(p.former_campaign_name)}”, which was deleted.
      Restore it from <a href="#/trash">Recently deleted</a> to link it again, or choose another campaign.</div>`;
  } else {
    summary = `<div class="notice warn">Not in a campaign yet. Choose one so its brief and rules apply.</div>`;
  }
  return `
    <section class="card stack" id="campaign-card">
      <div class="step-label">Campaign</div>
      ${summary}
      <div>
        <label class="field" for="p-campaign">${c ? "Move to another campaign" : "Choose a campaign"}</label>
        <select id="p-campaign">
          <option value=""${p.campaign_id ? "" : " selected"}>Unassigned</option>
          ${options}
        </select>
      </div>
    </section>`;
}

function sourcePickerHtml(p) {
  const c = p.campaign;
  if (!c) return "";
  const m = p.source_match;
  let hint = "";
  if (m && m.source_id) {
    const s = c.sources.find((x) => x.id === m.source_id);
    hint = p.campaign_source_id === m.source_id
      ? `<p class="small ok-text" style="margin:0">✓ The saved YouTube video is from ${esc(m.handle)}, one of this campaign's sources.</p>`
      : `<div class="notice ok small">The saved YouTube video is from ${esc(m.handle)}, which matches “${esc(s ? s.label : m.handle)}”.
          <div style="margin-top:6px"><button type="button" class="btn small" id="use-match" data-source="${esc(m.source_id)}">Use this source</button></div></div>`;
  } else if (m) {
    hint = `<div class="notice warn small">The saved YouTube video is from ${esc(m.handle)}, which isn't one of this campaign's sources.
      Check you have permission, or add the channel on the campaign page if it's approved.</div>`;
  }
  return `
    <section class="card stack" id="source-picker">
      <div>
        <div class="step-label">Source check</div>
        <h2>Where this video comes from</h2>
        <p class="small muted">${c.sources.length ? "Pick the campaign source this video was taken from." :
          `This campaign has no content sources yet. <a href="#/c/${esc(c.id)}">Add them on the campaign page.</a>`}</p>
      </div>
      ${c.sources.length ? `
        <select id="p-source" aria-label="Campaign source of this video">
          <option value=""${p.campaign_source_id ? "" : " selected"}>Not chosen yet</option>
          ${c.sources.map((s) => `<option value="${esc(s.id)}"${p.campaign_source_id === s.id ? " selected" : ""}>${esc(s.label || s.url)} (${esc(SOURCE_TYPE_LABELS[s.type] || s.type)})</option>`).join("")}
          <option value="other"${p.campaign_source_id === "other" ? " selected" : ""}>Not one of these sources</option>
        </select>` : ""}
      ${hint}
      ${p.campaign_source_id === "other" ? `<p class="small warn-text" style="margin:0">This campaign may only allow its listed sources. Make sure you have permission.</p>` : ""}
    </section>`;
}

function captionRuleHints(c, platform) {
  if (!c) return `<p class="small muted" style="margin:0">Choose a campaign to see its caption rules.</p>`;
  const r = c.rules.caption;
  const first = r.first_line[platform] || r.first_line.any;
  const bits = [];
  if (first) bits.push(`First line must be: <strong>${esc(first)}</strong>`);
  if (r.required_mentions.length) bits.push(`Mention: ${r.required_mentions.map(esc).join(", ")}`);
  if (r.required_hashtags.length) bits.push(`Hashtags: ${r.required_hashtags.map(esc).join(" ")}`);
  if (r.prohibited_phrases.length) bits.push(`Don't use: ${r.prohibited_phrases.map(esc).join(", ")}`);
  if (r.language) bits.push(`Language: ${esc(r.language)}`);
  if (r.unique_caption_required) bits.push("Must be your own words (no copying or rewording)");
  return bits.length ? `<ul class="hints">${bits.map((b) => `<li>${b}</li>`).join("")}</ul>`
    : `<p class="small muted" style="margin:0">This campaign has no caption rules set.</p>`;
}

function captionsHtml(p) {
  const drafts = p.caption_drafts || {};
  let tab = "tiktok";
  try { tab = sessionStorage.getItem("clipper-caption-tab") || "tiktok"; } catch { /* ignore */ }
  return `
    <section class="card stack" id="captions">
      <div>
        <div class="step-label">Step 3</div>
        <h2>Caption drafts</h2>
        <p class="small muted">Write or paste the caption you plan to use on each platform. They're checked against
          ${p.campaign ? "this campaign's rules" : "the campaign's rules"} in the next step. Nothing is posted.</p>
      </div>
      <div class="tabs three" role="tablist" aria-label="Platform">
        ${CAPTION_PLATFORMS.map(([k, l]) => `<button type="button" role="tab" class="tab" data-ctab="${k}" aria-selected="${tab === k}">${l}${drafts[k] ? " ✓" : ""}</button>`).join("")}
      </div>
      ${CAPTION_PLATFORMS.map(([k, l]) => `
        <div data-cpanel="${k}" class="stack" ${tab === k ? "" : "hidden"}>
          ${captionRuleHints(p.campaign, k)}
          <textarea data-caption="${k}" maxlength="5000" aria-label="${l} caption" placeholder="${l} caption…">${esc(drafts[k] || "")}</textarea>
          <div class="row spread">
            <span class="small muted" data-count="${k}">${(drafts[k] || "").length} characters</span>
            <span class="row">
              ${p.campaign && (p.campaign.rules.caption.first_line[k] || p.campaign.rules.caption.first_line.any)
                ? `<button type="button" class="btn small" data-insert-first="${k}">Add required first line</button>` : ""}
              <button type="button" class="btn small" data-copy="${k}">Copy</button>
            </span>
          </div>
        </div>`).join("")}
      <div class="row"><button type="button" class="btn primary" id="save-captions">Save caption drafts</button>
        <span class="small muted" id="captions-dirty"></span></div>
    </section>`;
}

function statusHtml(p) {
  const c = p.campaign;
  const briefOk = (c && (c.brief.text || c.brief.file)) || p.has_brief;
  const captionsOk = Object.values(p.caption_drafts || {}).some((t) => (t || "").trim());
  const item = (ok, text) => `<li class="${ok ? "done" : "todo"}"><span class="mark">${ok ? "✓" : "○"}</span><span>${text}</span></li>`;
  return `
    <section class="card">
      <div class="step-label">Status</div>
      <ul class="checklist">
        ${item(!!c, "In a campaign")}
        ${item(p.has_video, "Source video added")}
        ${item(!!briefOk, "Brief available (campaign brief or project notes)")}
        ${item(captionsOk, "Caption drafts written")}
        <li class="todo" id="status-compliance"><span class="mark">○</span><span>Compliance check <span class="muted small">(see Step 4)</span></span></li>
        <li class="todo"><span class="mark">○</span><span>Find 5 moments <span class="muted small">(later phase)</span></span></li>
      </ul>
    </section>`;
}

function engagementRate(post, formula) {
  const f = formula || DEFAULT_FORMULA;
  const den = post[f.denominator];
  if (!den) return null;
  const num = f.numerator.reduce((sum, k) => sum + (post[k] || 0), 0);
  return (num / den) * 100;
}

function formulaText(f) {
  return `(${f.numerator.join(" + ")}) ÷ ${f.denominator} × 100`;
}

function performanceHtml(p) {
  const c = p.campaign;
  const perf = c ? c.rules.performance : null;
  const formula = perf && perf.engagement_formula;
  const posts = p.performance || [];
  const num = (name, label) => `<label class="pf"><span class="small">${label}</span><input type="number" inputmode="numeric" min="0" step="1" data-pf="${name}"></label>`;
  return `
    <details class="card sec" id="performance" data-sec="performance">
      <summary><span>After posting</span><span class="badge">${posts.length} post${posts.length === 1 ? "" : "s"}</span></summary>
      <div class="sec-body stack">
        <p class="small muted" style="margin:0">After you post a clip yourself, enter its numbers here to check the campaign's
          performance rules. The app never posts and never reads your social accounts.</p>
        ${perf && perf.min_engagement_rate_pct != null ? `<p class="small" style="margin:0">Campaign minimum: <strong>${perf.min_engagement_rate_pct}%</strong> engagement.
          Formula: ${formula ? esc(formulaText(formula)) + " (set by the campaign)" : esc(formulaText(DEFAULT_FORMULA)) + " <span class=\"warn-text\">(default: the campaign doesn't say; you'll confirm it in the compliance step)</span>"}</p>` : ""}
        ${perf && perf.audience_tier ? `<p class="small" style="margin:0">Audience required: <strong>${esc(perf.audience_tier)}</strong>. This can't be checked automatically; tick it per post once you've verified it.</p>` : ""}
        ${posts.map((x) => {
          const rate = engagementRate(x, formula);
          return `<div class="post">
            <div><strong>${esc(PLATFORM_LABELS[x.platform] || x.platform)}</strong>${x.posted_at ? ` · ${esc(x.posted_at)}` : ""}
              ${x.post_url ? `<a class="small" href="${esc(x.post_url)}" target="_blank" rel="noopener noreferrer"> open post</a>` : ""}</div>
            <div class="small muted">${["views", "likes", "comments", "shares", "saves", "followers", "reach"].filter((k) => x[k] != null).map((k) => `${k}: ${Number(x[k]).toLocaleString()}`).join(" · ") || "No numbers yet"}</div>
            <div class="small">Engagement: ${rate == null ? `<span class="muted">needs ${esc((formula || DEFAULT_FORMULA).denominator)}</span>` : `<strong>${rate.toFixed(2)}%</strong>`}
              ${x.audience_tier_confirmed ? ` · <span class="ok-text">audience tier confirmed</span>` : ""}</div>
            <button type="button" class="btn small danger" data-rm-post="${esc(x.id)}">Delete</button>
          </div>`;
        }).join("")}
        <div class="stack add-post">
          <strong class="small">Add a post</strong>
          <select data-pf="platform" aria-label="Platform">${POST_PLATFORMS.map(([k, l]) => `<option value="${k}">${esc(l)}</option>`).join("")}</select>
          <input type="url" data-pf="post_url" inputmode="url" autocapitalize="off" placeholder="Post link (optional)">
          <label class="pf"><span class="small">Posted on</span><input type="date" data-pf="posted_at"></label>
          <div class="pf-grid">${num("views", "Views")}${num("likes", "Likes")}${num("comments", "Comments")}${num("shares", "Shares")}${num("saves", "Saves")}${num("followers", "Followers")}${num("reach", "Reach")}</div>
          <label class="check small"><input type="checkbox" data-pf="audience_tier_confirmed"><span>I've verified the audience tier for this post</span></label>
          <button type="button" class="btn" id="add-post">Add post</button>
        </div>
      </div>
    </details>`;
}

function bindProjectCampaign(p) {
  const sel = document.getElementById("p-campaign");
  if (sel) sel.addEventListener("change", async () => {
    const target = sel.value || null;
    const name = target ? (projectCampaigns.find((c) => c.id === target) || {}).name : "Unassigned";
    const msg = p.campaign_id
      ? `Move this project to “${name}”? Its source choice and any checks you confirmed are cleared. The video, notes and caption drafts are kept.`
      : `Put this project in “${name}”?`;
    if (!confirm(msg)) { sel.value = p.campaign_id || ""; return; }
    try {
      renderProject(await api("PATCH", `/api/projects/${p.id}`, { campaign_id: target }));
      toast(target ? `Now in “${name}”` : "Project is now Unassigned");
    } catch (e) { toast(e.message, true); sel.value = p.campaign_id || ""; }
  });

  const src = document.getElementById("p-source");
  const saveSource = async (value) => {
    try {
      renderProject(await api("PATCH", `/api/projects/${p.id}`, { campaign_source_id: value || null }));
      toast("Source saved");
    } catch (e) { toast(e.message, true); }
  };
  if (src) src.addEventListener("change", () => saveSource(src.value));
  const useMatch = document.getElementById("use-match");
  if (useMatch) useMatch.addEventListener("click", () => saveSource(useMatch.dataset.source));

  const copyNotes = document.getElementById("copy-notes");
  if (copyNotes) copyNotes.addEventListener("click", async () => {
    if (!confirm(`Add these notes to the end of “${p.campaign.name}”'s brief? The project keeps its notes too.`)) return;
    try {
      const c = await api("GET", `/api/campaigns/${p.campaign.id}`);
      const text = [c.brief.text, `Notes from project “${p.name}”:\n${p.brief_text}`].filter(Boolean).join("\n\n");
      await api("PATCH", `/api/campaigns/${p.campaign.id}`, { brief: { text } });
      toast("Notes added to the campaign brief");
    } catch (e) { toast(e.message, true); }
  });

  // caption drafts
  const dirty = () => { const d = document.getElementById("captions-dirty"); if (d) d.textContent = "Not saved yet"; };
  app.querySelectorAll("[data-ctab]").forEach((b) => b.addEventListener("click", () => {
    try { sessionStorage.setItem("clipper-caption-tab", b.dataset.ctab); } catch { /* ignore */ }
    app.querySelectorAll("[data-ctab]").forEach((x) => x.setAttribute("aria-selected", String(x === b)));
    app.querySelectorAll("[data-cpanel]").forEach((x) => { x.hidden = x.dataset.cpanel !== b.dataset.ctab; });
  }));
  app.querySelectorAll("[data-caption]").forEach((t) => t.addEventListener("input", () => {
    app.querySelector(`[data-count="${t.dataset.caption}"]`).textContent = `${t.value.length} characters`;
    dirty();
  }));
  app.querySelectorAll("[data-insert-first]").forEach((b) => b.addEventListener("click", () => {
    const k = b.dataset.insertFirst;
    const r = p.campaign.rules.caption.first_line;
    const first = r[k] || r.any;
    const t = app.querySelector(`[data-caption="${k}"]`);
    if (t.value.split("\n")[0].trim() !== first) t.value = first + (t.value ? "\n" + t.value : "");
    t.dispatchEvent(new Event("input"));
  }));
  app.querySelectorAll("[data-copy]").forEach((b) => b.addEventListener("click", async () => {
    const t = app.querySelector(`[data-caption="${b.dataset.copy}"]`);
    try { await navigator.clipboard.writeText(t.value); toast("Caption copied"); }
    catch { t.select(); toast("Select the text and tap Copy.", true); }
  }));
  const saveCaps = document.getElementById("save-captions");
  if (saveCaps) saveCaps.addEventListener("click", async () => {
    const drafts = {};
    app.querySelectorAll("[data-caption]").forEach((t) => { drafts[t.dataset.caption] = t.value; });
    try {
      renderProject(await api("PATCH", `/api/projects/${p.id}`, { caption_drafts: drafts }));
      toast("Caption drafts saved");
    } catch (e) { toast(e.message, true); }
  });

  // post stats
  const perfBox = document.getElementById("performance");
  const keepOpen = (np) => { renderProject(np); const d = document.getElementById("performance"); if (d) d.open = true; };
  app.querySelectorAll("[data-rm-post]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm("Delete these post stats?")) return;
    try { keepOpen(await api("PATCH", `/api/projects/${p.id}`, { performance: p.performance.filter((x) => x.id !== b.dataset.rmPost) })); }
    catch (e) { toast(e.message, true); }
  }));
  const addPost = document.getElementById("add-post");
  if (addPost) addPost.addEventListener("click", async () => {
    const box = perfBox.querySelector(".add-post");
    const val = (k) => box.querySelector(`[data-pf="${k}"]`);
    const entry = { platform: val("platform").value, post_url: val("post_url").value.trim(),
      posted_at: val("posted_at").value || null, audience_tier_confirmed: val("audience_tier_confirmed").checked };
    for (const k of ["views", "likes", "comments", "shares", "saves", "followers", "reach"]) {
      const raw = val(k).value.trim();
      entry[k] = raw === "" ? null : Number(raw);
    }
    try {
      keepOpen(await api("PATCH", `/api/projects/${p.id}`, { performance: [...(p.performance || []), entry] }));
      toast("Post stats added");
    } catch (e) { toast(e.message, true); }
  });
}
