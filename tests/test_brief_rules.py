"""The brief rule finder suggests, never applies, and flags contradictions."""

import json
import unittest
from pathlib import Path

from clipper.brief_rules import find_rules

EXAMPLE = json.loads((Path(__file__).resolve().parent.parent / "clipper/examples/foltyn_gta.json").read_text())

PODCAST = """Podcast clips brief
Clips must be 15-60 seconds long.
Use #ad and #sponsored in every caption. Do not use #fyp.
Tag @hostname in the caption.
Post at least 3 clips per week on TikTok and Instagram Reels.
Videos should be 9:16, 1080x1920.
Later: clips can be up to 90 seconds.
Engagement rate of at least 2%.
Captions in English.
No negativity toward @hostname.
Contact team@brand.com with questions.
Source episodes are 20-40 minutes long."""


def keyset(result):
    return {(s["section"], s["field"], s["op"], str(s["value"])) for s in result["suggestions"]}


class FinderTest(unittest.TestCase):
    def test_example_brief(self):
        r = find_rules(EXAMPLE["brief"]["text"])
        keys = keyset(r)
        for expected in [
            ("caption", "first_line.instagram", "set", "@realfoltyn"),
            ("caption", "first_line.youtube", "set", "@FoltynFamily"),
            ("caption", "first_line.tiktok", "set", "@klfoltyn"),
            ("performance", "audience_tier", "set", "T1"),
            ("performance", "min_engagement_rate_pct", "set", "0.75"),
            ("content", "excluded_topics", "add", "GTA 5"),
            ("branding", "prohibited_logos", "add", "Stake"),
            ("branding", "prohibited_logos", "add", "Rainbet"),
            ("branding", "prohibited_logos", "add", "Kalshi"),
            ("submission", "prohibited_post_types", "add", "Story shares"),
            ("submission", "prohibited_post_types", "add", "Collaboration posts"),
            ("content", "duplicates.no_reposts", "set", "True"),
            ("content", "duplicates.unique_edit_required", "set", "True"),
            ("caption", "unique_caption_required", "set", "True"),
            ("content", "freshness.mode", "set", "new_only"),
            ("clip", "platforms", "add", "tiktok"),
        ]:
            self.assertIn(expected, keys)
        self.assertTrue(any("formula" in u["text"] for u in r["unclear"]))
        for s in r["suggestions"]:
            self.assertTrue(s["evidence"])   # every suggestion shows where it came from
            self.assertFalse(s["already"])   # no rules passed in

    def test_already_flags_compare_with_current_rules(self):
        r = find_rules(EXAMPLE["brief"]["text"], EXAMPLE["rules"])
        by_key = {(s["field"], str(s["value"])): s["already"] for s in r["suggestions"]}
        self.assertTrue(by_key[("first_line.tiktok", "@klfoltyn")])
        self.assertTrue(by_key[("prohibited_logos", "Kalshi")])
        r = find_rules(EXAMPLE["brief"]["text"], {"caption": {"first_line": {"tiktok": ""}}})
        self.assertFalse(next(s for s in r["suggestions"] if s["field"] == "first_line.tiktok")["already"])

    def test_podcast_brief_and_conflicts(self):
        r = find_rules(PODCAST)
        keys = keyset(r)
        for expected in [
            ("caption", "required_hashtags", "add", "#ad"),
            ("caption", "required_hashtags", "add", "#sponsored"),
            ("caption", "prohibited_phrases", "add", "#fyp"),
            ("caption", "required_mentions", "add", "@hostname"),
            ("clip", "clips_required", "set", "3"),
            ("clip", "min_resolution", "set", "1080x1920"),
            ("clip", "aspect_ratio", "set", "9:16"),
            ("caption", "language", "set", "English"),
            ("performance", "min_engagement_rate_pct", "set", "2.0"),
            ("clip", "platforms", "add", "instagram"),
        ]:
            self.assertIn(expected, keys)
        # two different maximum lengths → flagged, not guessed
        lengths = [s for s in r["suggestions"] if s["field"] in ("min_seconds", "max_seconds")]
        self.assertTrue(lengths and all(s["conflict"] for s in lengths))
        self.assertTrue(any("different clip lengths" in u["text"] for u in r["unclear"]))
        # the 20–40 minute source episodes are not clip lengths
        self.assertNotIn(("clip", "max_seconds", "set", "2400.0"), keys)
        # a mention in a negative sentence, and an e-mail address, are not required mentions
        mentions = [s for s in r["suggestions"] if s["field"] == "required_mentions"]
        self.assertEqual([s["value"] for s in mentions], ["@hostname"])
        self.assertEqual(mentions[0]["evidence"], "Tag @hostname in the caption.")

    def test_no_example_values_leak_into_other_briefs(self):
        keys = " ".join(map(str, keyset(find_rules(PODCAST)))).lower()
        for word in ["klfoltyn", "realfoltyn", "foltynfamily", "gta 5", "stake", "kalshi", "t1"]:
            self.assertNotIn(word, keys)

    def test_empty_and_plain_text(self):
        self.assertEqual(find_rules(""), {"suggestions": [], "unclear": []})
        self.assertEqual(find_rules("Have fun and be creative.")["suggestions"], [])


if __name__ == "__main__":
    unittest.main()
