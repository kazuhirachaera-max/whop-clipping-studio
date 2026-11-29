/* Clipping Studio: Step 4 · Compliance check (milestone 5).
   Shows the server's results; never approves, posts or contacts social media. */
"use strict";

const C_STATUS = {
  fail: { label: "FAIL", cls: "st-fail" },
  review: { label: "REVIEW REQUIRED", cls: "st-review" },
  not_verified: { label: "NOT VERIFIED", cls: "st-nv" },
  pass: { label: "PASS", cls: "st-pass" },
  not_applicable: { label: "NOT APPLICABLE", cls: "st-na" },
};
const C_BUCKETS = [["fail", "Fix these"], ["review", "Check these yourself"], ["not_verified", "Missing information"],
  ["pass", "Passed"], ["not_applicable", "Not applicable"]];
const C_GROUPS = { campaign: "Campaign", source: "Source", captions: "Captions", branding: "Branding",
  output: "Final clips", quality: "Quality", engagement: "Engagement", posting: "Posting", guidelines: "Global guideline" };
const C_METHOD = { automatic: "Automatic check", manual: "Your check", confirmed: "Answered by you" };

function complianceCardHtml(p) {
  return `
    <section class="card stack" id="compliance">
      <div>
        <div class="step-label">Step 4</div>
        <h2>Compliance check</h2>
        <p class="small muted">Checks this project against ${p.campaign ? `“${esc(p.campaign.name)}”'s rules` : "its campaign's rules"}
          and the global guidelines. It's for your review only: the app never approves or posts anything.</p>
      </div>
      <div id="compliance-body" class="stack"><p class="small muted" style="margin:0">Checking…</p></div>
    </section>`;
}

async function loadCompliance(p) {
  const here = location.hash;
  let r;
  try {
    r = await api("GET", `/api/projects/${p.id}/compliance`);
  } catch (e) {
    if (stale(here)) return;
    const body = document.getElementById("compliance-body");
    if (body) body.innerHTML = `<div class="notice err">${esc(e.message)}</div>`;
    return;
  }
  if (stale(here) || !document.getElementById("compliance-body")) return;
  renderCompliance(p, r);
}

function openBuckets() {
  try { return new Set(JSON.parse(sessionStorage.getItem("clipper-compliance-open") || '["fail","review","not_verified"]')); }
  catch { return new Set(["fail", "review", "not_verified"]); }
}
function rememberBuckets() {
  const open = [...document.querySelectorAll("#compliance-body details[data-bucket][open]")].map((d) => d.dataset.bucket);
  try { sessionStorage.setItem("clipper-compliance-open", JSON.stringify(open)); } catch { /* ignore */ }
}

function checkHtml(c) {
  const st = C_STATUS[c.status];
  const answer = c.confirmation;
  return `
    <div class="chk ${st.cls}" data-check="${esc(c.id)}">
      <div class="chk-head"><strong>${esc(c.label)}</strong><span class="pill ${st.cls}">${st.label}</span></div>
      ${c.detail ? `<div class="small">${esc(c.detail)}</div>` : ""}
      ${c.fix && (c.status === "fail" || c.status === "review" || c.status === "not_verified") ? `<div class="small fix">→ ${esc(c.fix)}</div>` : ""}
      <div class="small muted">${esc(C_GROUPS[c.group] || c.group)} · ${esc(C_METHOD[c.method])}${c.mandatory ? "" : " · optional"}
        ${answer ? ` · ${answer.decision === "clear" ? "you marked it fine" : "you marked a problem"} on ${esc(fmtDate(answer.at))}${answer.note ? `: “${esc(answer.note)}”` : ""}` : ""}
        ${c.stale_confirmation ? ` · <span class="warn-text">your earlier answer no longer applies (something changed)</span>` : ""}</div>
      ${c.confirmable ? (answer
        ? `<div><button type="button" class="btn small" data-undo="${esc(c.id)}">Undo my answer</button></div>`
        : `<input type="text" class="chk-note" maxlength="500" placeholder="Note (optional)" aria-label="Note for ${esc(c.label)}">
           <div class="row"><button type="button" class="btn small" data-answer="clear">✓ Checked: fine</button>
           <button type="button" class="btn small danger" data-answer="problem">✗ Problem found</button></div>`) : ""}
    </div>`;
}

function renderCompliance(p, r) {
  const body = document.getElementById("compliance-body");
  if (!body) return;
  const open = openBuckets();
  const overall = C_STATUS[r.overall];
  const fails = r.mandatory_failures;
  const summary = {
    fail: `${fails} required check${fails === 1 ? "" : "s"} failed. Fix ${fails === 1 ? "it" : "them"} before posting.`,
    review: "Some required checks need you to look at them.",
    not_verified: "Some required information is missing, so it can't be verified yet.",
    pass: "All required checks pass. Look through the results, then decide yourself.",
  }[r.overall] || "";
  const rv = r.review;
  const reviewText = rv.state === "reviewed"
    ? `You marked it <strong>${rv.review.decision === "proceed" ? "ready to proceed" : "not ready yet"}</strong> on ${esc(fmtDate(rv.review.at))}${rv.review.note ? `: “${esc(rv.review.note)}”` : ""}.`
    : rv.state === "review_required"
      ? `The results changed since your review on ${esc(fmtDate(rv.previous.at))}. Please review again.`
      : "You haven't reviewed these results yet.";
  body.innerHTML = `
    <div class="c-overall ${overall.cls}">
      <div class="row spread"><span class="small">Overall</span><span class="pill ${overall.cls}">${overall.label}</span></div>
      <p style="margin:6px 0 0">${esc(summary)}</p>
      <div class="c-counts">${C_BUCKETS.map(([s, l]) => `<span class="pill ${C_STATUS[s].cls}" title="${esc(l)}">${C_STATUS[s].label} ${r.counts[s]}</span>`).join("")}</div>
      <div class="row spread" style="margin-top:8px"><span class="small">Your review</span><span class="pill ${rv.state === "reviewed" ? "st-pass" : "st-review"}">${esc(rv.label)}</span></div>
    </div>
    ${C_BUCKETS.map(([s, title]) => {
      const items = r.checks.filter((c) => c.status === s);
      if (!items.length) return "";
      const req = items.filter((c) => c.mandatory), opt = items.filter((c) => !c.mandatory);
      // Failed checks are always shown open: a failure must never be hidden.
      return `<details class="sub" data-bucket="${s}"${open.has(s) || s === "fail" ? " open" : ""}>
        <summary><span class="pill ${C_STATUS[s].cls}">${items.length}</span>&nbsp; ${esc(title)}</summary>
        <div class="stack">${req.map(checkHtml).join("")}
          ${opt.length ? `<p class="small muted" style="margin:4px 0 0">Optional (doesn't affect the overall result):</p>${opt.map(checkHtml).join("")}` : ""}</div>
      </details>`;
    }).join("")}
    <div class="review-box stack">
      <strong>Your decision</strong>
      <p class="small" style="margin:0">${reviewText}</p>
      <textarea id="review-note" class="short" maxlength="500" placeholder="Note (optional)"></textarea>
      <button type="button" class="btn primary" id="review-proceed"${fails ? " disabled" : ""}>Reviewed: ready to proceed</button>
      ${fails ? `<p class="small warn-text" style="margin:0">Not available while ${fails} required check${fails === 1 ? "" : "s"} fail${fails === 1 ? "s" : ""}.</p>` : ""}
      <button type="button" class="btn" id="review-hold">Reviewed: not ready yet</button>
      <p class="small muted" style="margin:0">This only records your decision. Nothing is approved, uploaded or posted by the app: you post yourself.</p>
    </div>`;

  body.querySelectorAll("details[data-bucket]").forEach((d) => d.addEventListener("toggle", rememberBuckets));
  const after = (res, msg) => { renderCompliance(p, res); updateComplianceStatus(res); toast(msg); };
  body.querySelectorAll("[data-answer]").forEach((b) => b.addEventListener("click", async () => {
    const box = b.closest("[data-check]");
    b.disabled = true;
    try {
      const res = await api("POST", `/api/projects/${p.id}/compliance/confirm`, {
        check_id: box.dataset.check, decision: b.dataset.answer, note: box.querySelector(".chk-note").value });
      after(res, b.dataset.answer === "clear" ? "Marked as fine" : "Marked as a problem");
    } catch (e) { toast(e.message, true); b.disabled = false; }
  }));
  body.querySelectorAll("[data-undo]").forEach((b) => b.addEventListener("click", async () => {
    try {
      after(await api("DELETE", `/api/projects/${p.id}/compliance/confirm/${encodeURIComponent(b.dataset.undo)}`), "Answer removed");
    } catch (e) { toast(e.message, true); }
  }));
  const review = async (decision) => {
    try {
      const res = await api("POST", `/api/projects/${p.id}/compliance/review`,
        { decision, note: document.getElementById("review-note").value });
      after(res, decision === "proceed" ? "Recorded: ready to proceed" : "Recorded: not ready yet");
    } catch (e) { toast(e.message, true); }
  };
  document.getElementById("review-proceed").addEventListener("click", () => review("proceed"));
  document.getElementById("review-hold").addEventListener("click", () => review("hold"));
  updateComplianceStatus(r);
}

function updateComplianceStatus(r) {
  const li = document.getElementById("status-compliance");
  if (!li) return;
  const done = r.review.state === "reviewed";
  li.className = done ? "done" : "todo";
  li.innerHTML = `<span class="mark">${done ? "✓" : "○"}</span><span>Compliance: ${esc(C_STATUS[r.overall].label)}
    <span class="muted small">· ${esc(r.review.label)}</span></span>`;
}
