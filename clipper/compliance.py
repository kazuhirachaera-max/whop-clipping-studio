"""Universal compliance checker. Pure functions: no files, no network, no writes.

evaluate() reads ONLY:
  * the project,
  * the project's OWN campaign (never any other campaign's rules),
  * the effective global guidelines for that campaign,
  * other projects in the SAME campaign (only to spot duplicate captions/videos).

Statuses:
  PASS            requirement satisfied
  FAIL            requirement violated
  REVIEW          REVIEW REQUIRED: a person has to check it
  NOT_VERIFIED    not enough information yet
  NA              NOT APPLICABLE: the rule isn't set or doesn't apply

The overall status is the worst status among MANDATORY checks (FAIL > REVIEW > NOT_VERIFIED >
PASS). A campaign with no rules can never be PASS. Nothing here approves or publishes anything.

Manual checks can be answered by the user ("clear" = passes, "problem" = fails). An answer is
tied to a rule_hash of what was checked; if the rule, video or caption changes, it's ignored.
Automatic checks can never be overridden by an answer.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re

PASS, FAIL, REVIEW, NOT_VERIFIED, NA = "pass", "fail", "review", "not_verified", "not_applicable"
STATUS_LABELS = {PASS: "PASS", FAIL: "FAIL", REVIEW: "REVIEW REQUIRED",
                 NOT_VERIFIED: "NOT VERIFIED", NA: "NOT APPLICABLE"}
SEVERITY = {FAIL: 4, REVIEW: 3, NOT_VERIFIED: 2, PASS: 1, NA: 0}
CAPTION_PLATFORMS = {"tiktok": "TikTok", "instagram": "Instagram", "youtube": "YouTube"}
DEFAULT_FORMULA = {"numerator": ["likes", "comments", "shares", "saves"], "denominator": "views"}
SIMILAR, IDENTICAL = 0.80, 0.98
TOKEN_RE = re.compile(r"[@#][A-Za-z0-9._]+[A-Za-z0-9_]|[@#][A-Za-z0-9_]")
NEGATIVITY_RULE_RE = re.compile(r"negativ|disrespect|hate|insult|toxic|bash", re.I)
# A small, general word list. It can't judge tone, so a hit only asks for a human review.
NEGATIVE_WORDS = ["trash", "garbage", "terrible", "awful", "worst", "pathetic", "stupid", "idiot",
                  "dumb", "sucks", "suck", "hate", "hates", "loser", "clown", "fraud", "scam",
                  "fake", "cringe", "boring", "lame", "washed", "overrated", "disgusting", "ugly"]


def _h(*parts) -> str:
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _tokens(text: str) -> list[str]:
    return TOKEN_RE.findall(text or "")


def _has_token(text: str, token: str) -> bool:
    return re.search(r"(?<![\w@#])" + re.escape(token) + r"(?![\w])", text or "", re.I) is not None


def _has_phrase(text: str, phrase: str) -> bool:
    phrase = phrase.strip()
    if not phrase:
        return False
    if phrase[0] in "@#":
        return _has_token(text, phrase)
    pre = r"(?<!\w)" if phrase[0].isalnum() else ""
    post = r"(?!\w)" if phrase[-1].isalnum() else ""
    return re.search(pre + re.escape(phrase) + post, text or "", re.I) is not None


def _first_line(text: str) -> str:
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


def _normalise_caption(text: str, remove: list[str]) -> str:
    text = (text or "").lower()
    for item in remove:
        text = re.sub(re.escape(item.lower()), " ", text)
    return " ".join(re.sub(r"[^\w@# ]+", " ", text).split())


def engagement_rate(post: dict, formula: dict):
    den = post.get(formula["denominator"])
    if not den:
        return None
    return sum(post.get(k) or 0 for k in formula["numerator"]) / den * 100


def formula_text(f: dict) -> str:
    return f"({' + '.join(f['numerator'])}) ÷ {f['denominator']} × 100"


def count_rules(rules: dict) -> int:
    """How many campaign rules are actually set (the warning/fail severity alone doesn't count)."""
    n = 0

    def walk(v):
        nonlocal n
        if v is None or v == "":
            return  # not set (an explicit "No" still counts as set)
        if isinstance(v, list):
            n += 1 if v else 0
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        else:
            n += 1
    for group, value in (rules or {}).items():
        if group == "branding":
            walk(value.get("logo_required"))
            walk(value.get("prohibited_logos"))
        else:
            walk(value)
    return n


class _Checks:
    def __init__(self, confirmations: dict, campaign_id):
        self.items: list[dict] = []
        self.confirmations = confirmations or {}
        self.campaign_id = campaign_id

    def add(self, cid, group, label, status, *, mandatory=True, detail="", fix="", rule=None):
        self.items.append({"id": cid, "group": group, "label": label, "status": status,
                           "mandatory": mandatory, "method": "automatic", "detail": detail,
                           "fix": fix, "rule_hash": _h(self.campaign_id, cid, rule), "confirmable": False})

    def manual(self, cid, group, label, *, mandatory=True, detail="", fix="", rule=None,
               status=REVIEW):
        """A check only a person can answer. A current answer turns it into PASS or FAIL."""
        rule_hash = _h(self.campaign_id, cid, rule)
        item = {"id": cid, "group": group, "label": label, "status": status, "mandatory": mandatory,
                "method": "manual", "detail": detail, "fix": fix, "rule_hash": rule_hash,
                "confirmable": True, "confirmation": None}
        answer = self.confirmations.get(cid)
        if (isinstance(answer, dict) and answer.get("rule_hash") == rule_hash
                and answer.get("campaign_id") == self.campaign_id
                and answer.get("decision") in ("clear", "problem")):
            item["status"] = PASS if answer["decision"] == "clear" else FAIL
            item["method"] = "confirmed"
            item["confirmation"] = {k: answer.get(k) for k in ("decision", "note", "at")}
        elif isinstance(answer, dict):
            item["stale_confirmation"] = True  # answered before the rule/video/caption changed
        self.items.append(item)
        return item


def evaluate(project: dict, campaign: dict | None, guidelines: list[dict],
             same_campaign_projects: list[dict] | None = None) -> dict:
    """Return {overall, counts, checks, fingerprint, ...}. Reads its arguments only."""
    cid = campaign["id"] if campaign else None
    if campaign and project.get("campaign_id") != cid:
        raise ValueError("The campaign passed in is not this project's campaign.")
    others = [p for p in (same_campaign_projects or [])
              if p.get("id") != project.get("id") and cid and p.get("campaign_id") == cid]
    ck = _Checks(project.get("compliance_confirmations") or {}, cid)
    video = project.get("video") or None
    video_key = (video or {}).get("uploaded_at")

    # ---------------------------------------------------------------- campaign
    if not campaign:
        ck.add("campaign.assigned", "campaign", "Project is in a campaign", FAIL,
               detail="This project isn't in a campaign, so no campaign rules can be checked.",
               fix="Choose a campaign in the Campaign card at the top of the project.")
    else:
        ck.add("campaign.assigned", "campaign", "Project is in a campaign", PASS,
               detail=f"Rules come only from “{campaign['name']}”.")
        rules = campaign.get("rules") or {}
        n = count_rules(rules)
        if n == 0:
            ck.add("campaign.rules", "campaign", "Campaign has rules", NOT_VERIFIED,
                   detail="This campaign has no rules set, so nothing campaign-specific can be checked.",
                   fix="Open the campaign, add its brief and set its rules.")
        else:
            ck.add("campaign.rules", "campaign", "Campaign has rules", PASS, detail=f"{n} rule(s) set.")
        open_unclear = [u["text"] for u in campaign.get("unclear", []) if u.get("status") == "open"]
        if open_unclear:
            ck.add("campaign.unclear", "campaign", "No unclear campaign instructions", REVIEW,
                   detail="Open: " + " | ".join(open_unclear[:3]) + (" …" if len(open_unclear) > 3 else ""),
                   fix="Resolve them under Unclear instructions on the campaign page.")
        brief = campaign.get("brief") or {}
        if not (brief.get("text") or brief.get("file")):
            ck.add("campaign.brief", "campaign", "Campaign brief saved", REVIEW, mandatory=False,
                   detail="No brief is saved for this campaign.", fix="Paste or attach the brief on the campaign page.")

    # ---------------------------------------------------------------- source video
    if not video:
        ck.add("source.video", "source", "Source video added", NOT_VERIFIED,
               detail="No source video yet.", fix="Upload or import the video in Step 1.")
    else:
        ck.add("source.video", "source", "Source video added", PASS,
               detail=f"{video.get('original_name')} (MP4/MOV).")
        src = video.get("source") or {}
        if src.get("permission_confirmed_at"):
            ck.add("source.permission", "source", "Permission to use the video confirmed", PASS,
                   detail="You confirmed permission when adding the video.")
        else:
            ck.manual("source.permission", "source", "Permission to use the video confirmed",
                      detail="This video was added before permission was recorded.",
                      fix="Confirm you own it or have permission to use it.", rule=video_key)

    if campaign:
        rules = campaign.get("rules") or {}
        content = rules.get("content") or {}
        sources = campaign.get("sources") or []
        chosen = project.get("campaign_source_id")
        match = None
        ref = project.get("youtube_reference") or {}
        ref_handle = None
        m = re.match(r"^https://(?:www\.)?youtube\.com/(@[A-Za-z0-9._-]+)/?$", ref.get("channel_url") or "")
        if m:
            ref_handle = m.group(1)
            match = next((s for s in sources if (s.get("handle") or "").lower() == ref_handle.lower()), None)
        if content.get("sources_only") or sources:
            label = "Video comes from an approved campaign source"
            ids = {s["id"]: s for s in sources}
            if ref_handle and sources and not match and content.get("sources_only"):
                ck.add("source.approved", "source", label, FAIL,
                       detail=f"The saved YouTube video is from {ref_handle}, which isn't one of this campaign's sources.",
                       fix="Use a video from an approved source, or add the channel to the campaign if it's approved.",
                       rule=[sorted(ids), ref_handle])
            elif chosen in ids:
                ck.add("source.approved", "source", label, PASS,
                       detail=f"From “{ids[chosen].get('label') or ids[chosen]['url']}”.", rule=sorted(ids))
            elif chosen == "other":
                if content.get("sources_only"):
                    ck.add("source.approved", "source", label, FAIL,
                           detail="You marked it as not from this campaign's sources, but the campaign only allows its own sources.",
                           fix="Use a video from one of the campaign's sources.", rule=sorted(ids))
                else:
                    ck.manual("source.approved", "source", label,
                              detail="Not from one of the listed sources.",
                              fix="Confirm this source is allowed by the campaign.", rule=[sorted(ids), video_key])
            elif not sources:
                ck.add("source.approved", "source", label, NOT_VERIFIED,
                       detail="The campaign only allows its own sources, but none are listed.",
                       fix="Add the approved sources on the campaign page.")
            else:
                ck.add("source.approved", "source", label, REVIEW if match else NOT_VERIFIED,
                       detail=(f"The saved YouTube link matches “{match.get('label')}”; choose it in Source check."
                               if match else "You haven't said which campaign source this video comes from."),
                       fix="Pick the source in the Source check card.", rule=sorted(ids))
        else:
            ck.add("source.approved", "source", "Approved sources", NA, mandatory=False,
                   detail="This campaign doesn't restrict sources.")

        fresh = (content.get("freshness") or {}).get("mode")
        if fresh and fresh != "any":
            what = {"new_only": "a new upload", "after_date": f"uploaded after {content['freshness'].get('after_date')}",
                    "max_age": f"at most {content['freshness'].get('max_age_days')} days old"}.get(fresh, fresh)
            ck.manual("source.freshness", "source", "Content is new enough",
                      detail=f"The campaign wants content that is {what}. Upload dates can't be read for free.",
                      fix="Check the upload date on the source.", rule=[content.get("freshness"), video_key])
        topics = content.get("excluded_topics") or []
        if topics:
            title = ref.get("title") or ""
            hits = [t for t in topics if title and _has_phrase(title, t)]
            if hits:
                ck.add("source.excluded", "source", "No excluded topics", REVIEW,
                       detail=f"The YouTube title mentions: {', '.join(hits)}.",
                       fix="Check the video; the campaign doesn't allow this.", rule=[topics, title])
            else:
                ck.manual("source.excluded", "source", "No excluded topics",
                          detail=f"The video must not contain: {', '.join(topics)}. The video itself can't be inspected.",
                          fix="Watch it and confirm.", rule=[topics, video_key])
        if content.get("approved_categories"):
            ck.manual("source.category", "source", "Content is an approved category",
                      detail="Allowed: " + ", ".join(content["approved_categories"]) + ".",
                      rule=[content["approved_categories"], video_key])
        if content.get("prohibited_content"):
            ck.manual("source.prohibited", "source", "No prohibited content",
                      detail="Not allowed: " + "; ".join(content["prohibited_content"]) + ".",
                      fix="Watch the clip and confirm none of these appear.", rule=[content["prohibited_content"], video_key])
        if content.get("creator_restrictions"):
            ck.manual("source.creator", "source", "Creator or channel restrictions met",
                      detail=content["creator_restrictions"], rule=[content["creator_restrictions"], video_key])
        dup = content.get("duplicates") or {}
        if dup.get("no_reposts") or dup.get("unique_edit_required"):
            same = []
            for o in others:
                o_ref = (o.get("youtube_reference") or {}).get("video_id")
                o_vid = o.get("video") or {}
                if ref.get("video_id") and o_ref == ref.get("video_id"):
                    same.append(o.get("name"))
                elif video and o_vid and o_vid.get("original_name") == video.get("original_name") \
                        and o_vid.get("size") == video.get("size"):
                    same.append(o.get("name"))
            ck.manual("source.unique_edit", "source", "A genuinely unique edit (not a repost)",
                      detail=(f"Another project in this campaign uses the same source video: {', '.join(same)}. "
                              if same else "") + "Reposting the same clip isn't allowed.",
                      fix="Make sure this edit is clearly different from anything posted before.",
                      rule=[dup, video_key, sorted(same)])

    # ---------------------------------------------------------------- captions
    drafts = project.get("caption_drafts") or {}
    if campaign:
        cap = (campaign.get("rules") or {}).get("caption") or {}
        clip = (campaign.get("rules") or {}).get("clip") or {}
        first = cap.get("first_line") or {}
        platforms = {p for p in clip.get("platforms") or [] if p in CAPTION_PLATFORMS}
        platforms |= {p for p in CAPTION_PLATFORMS if first.get(p)}
        platforms |= {p for p in CAPTION_PLATFORMS if (drafts.get(p) or "").strip()}
        has_caption_rules = any([first.get("any"), *[first.get(p) for p in CAPTION_PLATFORMS],
                                 cap.get("required_mentions"), cap.get("required_hashtags"),
                                 cap.get("prohibited_phrases"), cap.get("min_length"), cap.get("max_length"),
                                 cap.get("language"), cap.get("unique_caption_required")])
        if not platforms and has_caption_rules:
            platforms = set(CAPTION_PLATFORMS)
        negativity = [x for x in (campaign.get("rules") or {}).get("content", {}).get("prohibited_content", [])
                      if NEGATIVITY_RULE_RE.search(x)]
        required_tokens = list(cap.get("required_mentions") or []) + list(cap.get("required_hashtags") or [])
        for p in sorted(platforms, key=list(CAPTION_PLATFORMS).index):
            name = CAPTION_PLATFORMS[p]
            text = drafts.get(p) or ""
            ckey = _h(text)
            req_first = first.get(p) or first.get("any") or ""
            if not text.strip():
                ck.add(f"caption.{p}.present", "captions", f"{name} caption written", NOT_VERIFIED,
                       mandatory=bool(has_caption_rules) or p in (clip.get("platforms") or []),
                       detail=f"No {name} caption drafted yet, so its rules can't be checked.",
                       fix=f"Write the {name} caption in Caption drafts.")
                continue
            if req_first:
                need = _tokens(req_first) or [req_first.strip()]
                line = _first_line(text)
                missing = [t for t in need if not (_has_token(line, t) if t[0] in "@#" else t.lower() in line.lower())]
                elsewhere = [t for t in missing if _has_phrase(text, t)]
                ck.add(f"caption.{p}.first_line", "captions", f"{name}: required first line", FAIL if missing else PASS,
                       detail=(f"The first line must include {', '.join(missing)}"
                               + (f" ({', '.join(elsewhere)} is in the caption, but not on the first line)" if elsewhere else "")
                               + "." if missing else f"First line includes {req_first}."),
                       fix=f"Start the {name} caption with: {req_first}" if missing else "", rule=req_first)
            if required_tokens:
                missing = [t for t in required_tokens if not _has_phrase(text, t)]
                ck.add(f"caption.{p}.required", "captions", f"{name}: required mentions and hashtags",
                       FAIL if missing else PASS,
                       detail=(f"Missing: {', '.join(missing)}." if missing else "All present: " + ", ".join(required_tokens) + "."),
                       fix=f"Add {', '.join(missing)} to the {name} caption." if missing else "", rule=required_tokens)
            if cap.get("prohibited_phrases"):
                found = [x for x in cap["prohibited_phrases"] if _has_phrase(text, x)]
                ck.add(f"caption.{p}.prohibited", "captions", f"{name}: no prohibited words", FAIL if found else PASS,
                       detail=(f"Contains: {', '.join(found)}." if found else "None of the prohibited words or phrases."),
                       fix=f"Remove {', '.join(found)}." if found else "", rule=cap["prohibited_phrases"])
            lo, hi = cap.get("min_length"), cap.get("max_length")
            if lo or hi:
                n = len(text)
                bad = (lo and n < lo) or (hi and n > hi)
                ck.add(f"caption.{p}.length", "captions", f"{name}: caption length", FAIL if bad else PASS,
                       detail=f"{n} characters (allowed: {lo or 0}–{hi or '∞'}).",
                       fix=("Shorten" if hi and n > hi else "Lengthen") + f" the {name} caption." if bad else "",
                       rule=[lo, hi])
            if negativity:
                hits = [w for w in NEGATIVE_WORDS if _has_phrase(text, w)]
                ck.add(f"caption.{p}.negativity", "captions", f"{name}: no negative language",
                       REVIEW if hits else PASS,
                       detail=(f"Contains “{', '.join(hits)}”. The campaign prohibits: {'; '.join(negativity)}."
                               if hits else "No negative words found (basic word check; tone isn't judged)."),
                       fix="Reword it so it can't read as negative toward the creator." if hits else "",
                       rule=negativity)
            if cap.get("language"):
                ck.manual(f"caption.{p}.language", "captions", f"{name}: caption language is {cap['language']}",
                          detail="Language isn't detected automatically.", rule=[cap["language"], ckey])

        if cap.get("unique_caption_required") or ((campaign.get("rules") or {}).get("content", {})
                                                  .get("duplicates") or {}).get("no_reposts"):
            mandated = required_tokens + [v for v in first.values() if v]
            worst = None
            for p, text in drafts.items():
                mine = _normalise_caption(text, mandated)
                if len(mine) < 15:
                    continue
                for o in others:
                    for op, otext in (o.get("caption_drafts") or {}).items():
                        theirs = _normalise_caption(otext, mandated)
                        if len(theirs) < 15:
                            continue
                        ratio = difflib.SequenceMatcher(None, mine, theirs).ratio()
                        if not worst or ratio > worst[0]:
                            worst = (ratio, p, o.get("name"), op)
            if worst and worst[0] >= SIMILAR:
                ratio, p, oname, op = worst
                ck.add("caption.duplicates", "captions", "Captions are unique within this campaign",
                       FAIL if ratio >= IDENTICAL else REVIEW,
                       detail=(f"Your {CAPTION_PLATFORMS.get(p, p)} caption is {round(ratio * 100)}% the same as the "
                               f"{CAPTION_PLATFORMS.get(op, op)} caption of “{oname}”."),
                       fix="Write a genuinely different caption.", rule=_h(drafts))
            else:
                ck.add("caption.duplicates", "captions", "Captions are unique within this campaign", PASS,
                       detail="Not similar to captions in this campaign's other projects (only this app's projects can be compared).")
            ck.manual("caption.own_words", "captions", "Captions are your own words",
                      detail="Not copied or merely reworded from other creators. Other people's captions can't be checked.",
                      rule=_h(drafts))

    # ---------------------------------------------------------------- branding
    if campaign:
        br = (campaign.get("rules") or {}).get("branding") or {}
        if br.get("logo_required"):
            logos = campaign.get("logos") or []
            settings = campaign.get("logo_settings") or {}
            problems = _logo_problems(campaign)
            if not logos:
                ck.add("branding.logo", "branding", "Campaign logo set up", FAIL,
                       detail="The campaign requires its logo, but none is uploaded.",
                       fix="Upload the logo under Logo & branding on the campaign page.")
            elif problems:
                ck.add("branding.logo", "branding", "Campaign logo set up", FAIL, detail=problems[0],
                       fix="Finish the logo settings on the campaign page.")
            else:
                ck.add("branding.logo", "branding", "Campaign logo set up", PASS,
                       detail="Logo uploaded and its placement is set.")
                ck.manual("branding.logo_rendered", "branding", "Logo appears in the final clip",
                          detail="The logo is added in the rendering phase; it isn't in any clip yet.",
                          fix="Check it once clips are rendered.", rule=[settings, video_key])
        if br.get("prohibited_logos"):
            sev = br.get("prohibited_logo_severity", "warning")
            ck.manual("branding.prohibited_logos", "branding", "No prohibited logos in the video",
                      detail=f"Must not appear: {', '.join(br['prohibited_logos'])} (campaign treats this as "
                             f"{'a fail' if sev == 'fail' else 'a warning'}). Logos can't be detected automatically yet.",
                      fix="Watch the clip and hide or cut any of these logos.", rule=[br["prohibited_logos"], sev, video_key])

    # ---------------------------------------------------------------- final clips (not rendered yet)
    if campaign:
        clip = (campaign.get("rules") or {}).get("clip") or {}
        bits = []
        if clip.get("min_seconds") or clip.get("max_seconds"):
            bits.append(f"length {clip.get('min_seconds') or 0:g}–{clip.get('max_seconds') or 0:g} s")
        if clip.get("clips_required"):
            bits.append(f"{clip['clips_required']} clips")
        if clip.get("aspect_ratio"):
            bits.append(f"aspect ratio {clip['aspect_ratio']}")
        if clip.get("min_resolution"):
            bits.append(f"at least {clip['min_resolution']}")
        if bits:
            ck.add("output.clips", "output", "Final clips meet the clip rules", NOT_VERIFIED,
                   detail="Pending: clips haven't been rendered yet. Required: " + ", ".join(bits) + ".",
                   fix="This is checked in the rendering phase.")

    # ---------------------------------------------------------------- quality (input only + manual)
    if video:
        w, h = video.get("width"), video.get("height")
        if w and h:
            short = min(w, h)
            ck.add("quality.source_size", "quality", "Source video resolution (input only)",
                   PASS if short >= 1080 else REVIEW, mandatory=False,
                   detail=f"Source is {w}×{h}." + ("" if short >= 1080 else " Final clips may look soft."),
                   fix="" if short >= 1080 else "Use a higher-resolution source if you can.")
        else:
            ck.add("quality.source_size", "quality", "Source video resolution (input only)", NOT_VERIFIED,
                   mandatory=False, detail="Size unknown.", fix="Play the video once so the app can read its size.")
        ck.manual("quality.video", "quality", "Video quality is good",
                  detail="Sharp and smooth, not blurry, laggy or badly cropped. Video quality can't be inspected automatically.",
                  rule=video_key)
        ck.manual("quality.audio", "quality", "Audio quality is good",
                  detail="Clear, not distorted, too quiet or out of sync. Audio can't be inspected automatically.",
                  rule=video_key)

    # ---------------------------------------------------------------- engagement and posting
    if campaign:
        perf = (campaign.get("rules") or {}).get("performance") or {}
        posts = project.get("performance") or []
        minimum = perf.get("min_engagement_rate_pct")
        if minimum is not None:
            formula = perf.get("engagement_formula")
            using = formula or DEFAULT_FORMULA
            formula_ok = True
            if not formula:
                fc = ck.manual("engagement.formula", "engagement", "Engagement formula agreed",
                               detail=f"The campaign doesn't say how engagement is calculated. Default: {formula_text(DEFAULT_FORMULA)}.",
                               fix="Confirm the default matches the campaign, or set the formula on the campaign page.",
                               rule=[minimum])
                formula_ok = fc["status"] == PASS
            rates = [(x, engagement_rate(x, using)) for x in posts]
            known = [(x, r) for x, r in rates if r is not None]
            label = f"Engagement at least {minimum:g}%"
            if not posts:
                ck.add("engagement.rate", "engagement", label, NOT_VERIFIED,
                       detail="Not verified: no post stats yet. Enter them under After posting once you've posted.")
            elif not known:
                ck.add("engagement.rate", "engagement", label, NOT_VERIFIED,
                       detail=f"Not verified: posts are missing {using['denominator']}.",
                       fix=f"Add {using['denominator']} to the post stats.")
            else:
                low = [(x, r) for x, r in known if r < minimum]
                summary = "; ".join(f"{x['platform']}: {r:.2f}%" for x, r in known)
                missing = len(rates) - len(known)
                if not formula_ok:
                    ck.add("engagement.rate", "engagement", label, REVIEW,
                           detail=f"With the default formula: {summary} ({'would fail' if low else 'would pass'}). "
                                  "Confirm the formula first.",
                           fix="Answer “Engagement formula agreed” above.", rule=[minimum])
                elif low:
                    ck.add("engagement.rate", "engagement", label, FAIL,
                           detail=f"Below {minimum:g}%: " + "; ".join(f"{x['platform']} {r:.2f}%" for x, r in low)
                                  + f". Formula: {formula_text(using)}.",
                           fix="This post doesn't meet the campaign's minimum.", rule=[minimum, using])
                else:
                    ck.add("engagement.rate", "engagement", label, NOT_VERIFIED if missing else PASS,
                           detail=f"{summary}. Formula: {formula_text(using)}."
                                  + (f" {missing} post(s) lack {using['denominator']}." if missing else ""),
                           rule=[minimum, using])
        else:
            ck.add("engagement.rate", "engagement", "Minimum engagement", NA, mandatory=False,
                   detail="This campaign doesn't set a minimum engagement rate.")
        if perf.get("audience_tier"):
            tier = perf["audience_tier"]
            if not posts:
                ck.add("engagement.audience", "engagement", f"{tier} audience", NOT_VERIFIED,
                       detail="Not verified: no posts yet. Audience tier can't be checked automatically.")
            else:
                unconfirmed = [x for x in posts if not x.get("audience_tier_confirmed")]
                ck.add("engagement.audience", "engagement", f"{tier} audience",
                       REVIEW if unconfirmed else PASS,
                       detail=(f"{len(unconfirmed)} post(s) without your audience confirmation." if unconfirmed
                               else "You confirmed the audience tier for every post."),
                       fix="Tick the audience confirmation on each post." if unconfirmed else "")
        if perf.get("account_requirements"):
            ck.manual("engagement.account", "engagement", "Posting account meets the requirements",
                      detail=perf["account_requirements"], rule=perf["account_requirements"])
        if perf.get("other"):
            ck.manual("engagement.other", "engagement", "Other performance requirements", detail=perf["other"],
                      rule=perf["other"])

        sub = (campaign.get("rules") or {}).get("submission") or {}
        add = (campaign.get("rules") or {}).get("additional") or {}
        if sub.get("prohibited_post_types"):
            ck.manual("posting.types", "posting", "Not posted as a prohibited post type",
                      detail="Not allowed: " + ", ".join(sub["prohibited_post_types"]) + ".",
                      rule=sub["prohibited_post_types"])
        if add.get("special_restrictions"):
            ck.manual("posting.special", "posting", "Special restrictions followed",
                      detail=add["special_restrictions"], rule=add["special_restrictions"])
        if add.get("custom_instructions"):
            ck.manual("posting.custom", "posting", "Custom campaign instructions followed",
                      detail=add["custom_instructions"], rule=add["custom_instructions"])
        if sub.get("instructions"):
            ck.manual("posting.submission", "posting", "Submission instructions followed", mandatory=False,
                      detail=sub["instructions"], rule=sub["instructions"])

    # ---------------------------------------------------------------- global guidelines (kept separate)
    for g in guidelines or []:
        if g.get("mode") == "off":
            continue
        ck.manual(f"guideline:{g['id']}", "guidelines", g["text"], mandatory=g["mode"] == "required",
                  detail=("Required for this campaign." if g["mode"] == "required"
                          else "Recommended global guideline."), rule=[g["text"], g["mode"], video_key])

    checks = ck.items
    mandatory = [c for c in checks if c["mandatory"] and c["status"] != NA]
    overall = max((c["status"] for c in mandatory), key=SEVERITY.get, default=NOT_VERIFIED)
    counts = {s: sum(1 for c in checks if c["status"] == s) for s in STATUS_LABELS}
    fingerprint = _h(sorted((c["id"], c["status"]) for c in checks))
    return {"overall": overall, "overall_label": STATUS_LABELS[overall], "counts": counts,
            "mandatory_failures": sum(1 for c in mandatory if c["status"] == FAIL),
            "checks": checks, "fingerprint": fingerprint, "campaign_id": cid,
            "statuses": STATUS_LABELS}


def _logo_problems(campaign: dict) -> list[str]:
    from .campaigns import logo_settings_problems  # pure function, no I/O
    return logo_settings_problems(campaign)


def review_status(project: dict, result: dict) -> dict:
    """Not reviewed / Review required (results changed) / Reviewed by you. Never automatic."""
    review = project.get("compliance_review")
    if not isinstance(review, dict):
        return {"state": "not_reviewed", "label": "Not reviewed"}
    if review.get("fingerprint") != result["fingerprint"] or review.get("campaign_id") != result["campaign_id"]:
        return {"state": "review_required", "label": "Review required",
                "detail": "The results changed since you last reviewed them.", "previous": review}
    return {"state": "reviewed", "label": "Reviewed by you", "review": review}
