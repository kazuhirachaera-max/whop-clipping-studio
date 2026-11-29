"""Find likely rules in a campaign brief. Free, rule-based pattern matching (no AI).

Everything returned is a SUGGESTION: nothing is applied until the user accepts it, one by
one. Each suggestion shows the line of the brief it came from. When the brief seems to
contradict itself (e.g. two different clip lengths), the suggestions are marked as
conflicting and an "unclear" item is proposed instead of guessing.
"""

from __future__ import annotations

import hashlib
import re

PLATFORM_NAMES = {"tiktok": "TikTok", "instagram": "Instagram", "youtube": "YouTube",
                  "x": "X (Twitter)", "facebook": "Facebook", "snapchat": "Snapchat"}
PLATFORM_PATTERNS = {
    "tiktok": r"\btik\s*tok\b",
    "instagram": r"\binstagram\b|\binsta\b|\breels?\b",
    "youtube": r"\byoutube\b|\byt\b|\bshorts\b",
    "x": r"\btwitter\b|\bx\s*\(twitter\)",
    "facebook": r"\bfacebook\b|\bfb\b",
    "snapchat": r"\bsnapchat\b",
}
MENTION = re.compile(r"(?<![\w.@])@[A-Za-z0-9._]{2,30}[A-Za-z0-9_]")
HASHTAG = re.compile(r"(?<![\w&#])#[A-Za-z0-9_]{2,60}")
NEGATION = re.compile(r"\b(no|not|don'?t|do not|never|avoid|without|prohibited|banned|forbidden)\b")
STARTS_NEGATIVE = re.compile(r"^(no|don'?t|do not|never|avoid)\b", re.I)
UNIT = r"(seconds?|secs?|s|minutes?|mins?|m)\b"
LANGUAGES = ("english", "spanish", "german", "french", "portuguese", "italian", "polish",
             "dutch", "hindi", "arabic", "turkish", "japanese", "korean")
POST_TYPES = [(r"\bstor(?:y|ies)\s*(?:shares?|posts?|reposts?)?\b", "Story shares"),
              (r"\bcollab(?:oration)?s?\s*(?:posts?)?\b", "Collaboration posts"),
              (r"\bduets?\b", "Duets"), (r"\bstitch(?:es)?\b", "Stitches")]


def _clean(line: str) -> str:
    line = re.sub(r"^\s*(?:[-*•–·]|\d+[.)])\s*", "", line)
    return " ".join(line.split())


def _seconds(value: str, unit: str) -> float:
    return float(value) * (60 if unit.lower().startswith("m") else 1)


def _list_after_marker(line: str) -> list[str]:
    m = re.search(r"(?:such as|like|e\.g\.?|including|for example)\s*:?\s*(.+)$", line, re.I)
    if not m:
        return []
    items = re.split(r",|\bor\b|\band\b|/|;", m.group(1))
    out = []
    for item in items:
        item = item.strip(" .!)(\"'")
        if item and len(item) <= 40 and (item[0].isupper() or item[0].isdigit()):
            out.append(item)
    return out


class _Collector:
    def __init__(self, rules: dict | None):
        self.rules = rules or {}
        self.items: dict = {}

    def add(self, section, field, op, value, label, evidence):
        key = (section, field, op, str(value).lower())
        if key in self.items:
            return
        sid = hashlib.sha1("|".join(map(str, key)).encode()).hexdigest()[:12]
        self.items[key] = {"id": sid, "section": section, "field": field, "op": op,
                           "value": value, "label": label, "evidence": evidence,
                           "conflict": False, "already": self._already(section, field, op, value)}

    def _already(self, section, field, op, value) -> bool:
        current = self.rules.get(section)
        for key in field.split("."):
            if not isinstance(current, dict) or key not in current:
                return False
            current = current[key]
        if op == "add":
            return isinstance(current, list) and str(value).lower() in {str(v).lower() for v in current}
        return str(current).lower() == str(value).lower()


def find_rules(text: str, rules: dict | None = None) -> dict:
    """Return {"suggestions": [...], "unclear": [...]} for the brief text."""
    col = _Collector(rules)
    unclear: list[dict] = []
    first_line_context = bool(re.search(
        r"first[\s-]*line|start (?:the|your|each) caption|caption must (?:start|begin)", text or "", re.I))
    platforms_seen: dict = {}
    durations: list = []      # (min, max, evidence)
    rates: list = []
    aspects: dict = {}

    sentences = []
    for raw in (text or "").splitlines():
        cleaned = _clean(raw)
        # Judge each sentence on its own: "Use #ad. Do not use #fyp." has two different rules.
        sentences += [s.strip() for s in re.split(r"(?<=[.!?;])\s+", cleaned) if s.strip()]
    for line in sentences:
        low = line.lower()
        negative = bool(NEGATION.search(low))
        used = False
        plats = [p for p, pat in PLATFORM_PATTERNS.items() if re.search(pat, low)]
        for p in plats:
            platforms_seen.setdefault(p, line)

        mentions = MENTION.findall(line)
        if mentions and not negative:
            if len(plats) == 1 and first_line_context and plats[0] in ("tiktok", "instagram", "youtube"):
                p = plats[0]
                col.add("caption", f"first_line.{p}", "set", mentions[0],
                        f"Required first line on {PLATFORM_NAMES[p]}: {mentions[0]}", line)
                used = True
            elif plats or re.search(r"\b(tag|mention|include|caption|credit)\b", low):
                where = f" (on {PLATFORM_NAMES[plats[0]]})" if len(plats) == 1 else ""
                for m in mentions:
                    col.add("caption", "required_mentions", "add", m, f"Required mention{where}: {m}", line)
                used = True

        for tag in HASHTAG.findall(line):
            if negative:
                col.add("caption", "prohibited_phrases", "add", tag, f"Prohibited hashtag: {tag}", line)
            else:
                col.add("caption", "required_hashtags", "add", tag, f"Required hashtag: {tag}", line)
            used = True

        if re.search(r"clip|video|length|duration|long|short|second", low):
            for a, b, unit in re.findall(r"(\d{1,4})\s*(?:-|–|—|to)\s*(\d{1,4})\s*" + UNIT, line, re.I):
                lo, hi = _seconds(a, unit), _seconds(b, unit)
                if 0 < lo <= hi <= 600:
                    durations.append((lo, hi, line))
                    used = True
            for v, unit in re.findall(r"(?:at least|minimum(?: of)?|min\.?|no shorter than|longer than)\s*"
                                      r"(\d{1,4})\s*" + UNIT, line, re.I):
                if 0 < _seconds(v, unit) <= 600:
                    durations.append((_seconds(v, unit), None, line))
                    used = True
            for v, unit in re.findall(r"(?:at most|maximum(?: of)?|max\.?|up to|no longer than|under|"
                                      r"shorter than|less than)\s*(\d{1,4})\s*" + UNIT, line, re.I):
                if 0 < _seconds(v, unit) <= 600:
                    durations.append((None, _seconds(v, unit), line))
                    used = True

        if "engagement" in low or re.search(r"\bER\b", line):
            for v in re.findall(r"(\d+(?:\.\d+)?)\s*%", line):
                rates.append((float(v), line))
                used = True

        m = re.search(r"\b(?:T|tier\s*)([1-3])\b", line, re.I)
        if m and re.search(r"audience|tier", low):
            col.add("performance", "audience_tier", "set", f"T{m.group(1)}",
                    f"Audience tier: T{m.group(1)}", line)
            used = True

        for ratio in re.findall(r"\b(9:16|16:9|1:1|4:5)\b", line):
            aspects.setdefault(ratio, line)
            used = True
        for w, h in re.findall(r"\b(\d{3,4})\s*[x×]\s*(\d{3,4})\b", line):
            col.add("clip", "min_resolution", "set", f"{w}x{h}", f"Resolution: {w}x{h}", line)
            used = True
        m = re.search(r"\b(\d{1,3})\s+(?:clips|videos|posts|edits)\b", low)
        if m and re.search(r"at least|minimum|post|submit|create|make|deliver|required|need", low):
            col.add("clip", "clips_required", "set", int(m.group(1)),
                    f"Number of clips: {m.group(1)}", line)
            used = True

        if "logo" in low and negative:
            for brand in _list_after_marker(line):
                col.add("branding", "prohibited_logos", "add", brand, f"Prohibited logo: {brand}", line)
                used = True

        m = (re.match(r"^(?P<t>[\w .'&-]{2,40}?)\s+(?:content|clips|videos|footage|gameplay)?\s*"
                      r"(?:is|are)\s+not\s+allowed", line, re.I)
             or re.match(r"^no\s+(?P<t>[\w .'&-]{2,30}?)\s+(?:content|clips|footage|gameplay)\b", line, re.I))
        if m:
            topic = m.group("t").strip()
            col.add("content", "excluded_topics", "add", topic, f"Excluded topic: {topic}", line)
            used = True

        if negative:
            for pattern, name in POST_TYPES:
                if re.search(pattern, low):
                    col.add("submission", "prohibited_post_types", "add", name,
                            f"Prohibited post type: {name}", line)
                    used = True

        if re.search(r"\b(?:do not|don'?t|no)\s+repost", low):
            col.add("content", "duplicates.no_reposts", "set", True, "No reposting the same clips", line)
            used = True
        if re.search(r"unique edit|genuinely unique", low):
            col.add("content", "duplicates.unique_edit_required", "set", True,
                    "A genuinely unique edit is required", line)
            used = True
        if re.search(r"(?:steal|copy|copying|reword)\w*\s+(?:\w+\s+){0,2}captions?|unique captions?", low):
            col.add("caption", "unique_caption_required", "set", True, "Captions must be your own", line)
            used = True
        if re.search(r"\bonly new\b|\bnew(?:ly)?\s+(?:\w+\s+){0,3}(?:videos?|uploads?|content)\b|\blatest\b", low):
            col.add("content", "freshness.mode", "set", "new_only", "Only new uploads", line)
            used = True
        if re.search(r"caption|description", low):
            m = re.search(r"(?:under|max(?:imum)?(?: of)?|up to|no more than|less than|at most)\s*(\d{2,5})\s*char", low)
            if m:
                col.add("caption", "max_length", "set", int(m.group(1)),
                        f"Longest caption: {m.group(1)} characters", line)
                used = True
            m = re.search(r"(?:at least|minimum(?: of)?|min\.?)\s*(\d{1,5})\s*char", low)
            if m:
                col.add("caption", "min_length", "set", int(m.group(1)),
                        f"Shortest caption: {m.group(1)} characters", line)
                used = True
        m = re.search(r"\bin (" + "|".join(LANGUAGES) + r")\b", low)
        if m:
            col.add("caption", "language", "set", m.group(1).title(),
                    f"Caption language: {m.group(1).title()}", line)
            used = True

        if not used and STARTS_NEGATIVE.match(line):
            item = line.rstrip(".! ")[:300]
            col.add("content", "prohibited_content", "add", item, f"Prohibited: {item}", line)

    for p, evidence in platforms_seen.items():
        col.add("clip", "platforms", "add", p, f"Platform: {PLATFORM_NAMES[p]}", evidence)

    # Clip length: collect suggestions; if the brief disagrees with itself, flag it.
    mins = {d[0] for d in durations if d[0] is not None}
    maxs = {d[1] for d in durations if d[1] is not None}
    for lo, hi, evidence in durations:
        if lo is not None:
            col.add("clip", "min_seconds", "set", lo, f"Shortest clip: {lo:g} seconds", evidence)
        if hi is not None:
            col.add("clip", "max_seconds", "set", hi, f"Longest clip: {hi:g} seconds", evidence)
    if len(mins) > 1 or len(maxs) > 1:
        ranges = sorted({f"{d[0]:g}–{d[1]:g} s" if d[0] is not None and d[1] is not None
                         else (f"at least {d[0]:g} s" if d[0] is not None else f"at most {d[1]:g} s")
                         for d in durations})
        unclear.append({"text": "The brief gives different clip lengths: " + ", ".join(ranges)
                                + ". Check which one applies.",
                        "evidence": [d[2] for d in durations]})
        for s in col.items.values():
            if s["field"] in ("min_seconds", "max_seconds"):
                s["conflict"] = True

    for value, evidence in rates:
        col.add("performance", "min_engagement_rate_pct", "set", value,
                f"Minimum engagement rate: {value:g}%", evidence)
    if len({r[0] for r in rates}) > 1:
        unclear.append({"text": "The brief mentions different engagement rates: "
                                + ", ".join(sorted({f"{r[0]:g}%" for r in rates})) + ".",
                        "evidence": [r[1] for r in rates]})
        for s in col.items.values():
            if s["field"] == "min_engagement_rate_pct":
                s["conflict"] = True
    if rates and not re.search(r"engagement[^.\n]{0,40}(?:=|formula|calculated|divided|per)", text or "", re.I):
        unclear.append({"text": "The brief sets an engagement rate but doesn't say how it is "
                                "calculated. Confirm the formula.", "evidence": [rates[0][1]]})

    for ratio, evidence in aspects.items():
        col.add("clip", "aspect_ratio", "set", ratio, f"Aspect ratio: {ratio}", evidence)
    if len(aspects) > 1:
        unclear.append({"text": "The brief mentions more than one aspect ratio: "
                                + ", ".join(aspects) + ".", "evidence": list(aspects.values())})
        for s in col.items.values():
            if s["field"] == "aspect_ratio":
                s["conflict"] = True

    return {"suggestions": list(col.items.values()), "unclear": unclear}
