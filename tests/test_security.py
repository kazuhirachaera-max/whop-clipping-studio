"""File-system safety: nothing can be read or written outside the storage folders."""

import os
import unittest
from pathlib import Path

from clipper.storage import StoreError, safe_child

from helpers import DataTestCase


class SafeChildTest(DataTestCase):
    def test_plain_names_are_allowed(self):
        base = self.tmp / "campaigns"
        self.assertEqual(safe_child(base, "0123456789abcdef", "campaign.json"),
                         base.resolve() / "0123456789abcdef" / "campaign.json")

    def test_escapes_are_refused(self):
        base = self.tmp / "campaigns"
        for parts in [("..",), (".",), ("",), ("a/b",), ("..", "etc"), ("/etc/passwd",),
                      ("a\\b",), ("a\x00b",), ("%2e%2e",), ("%2E%2e", "x"), ("a%2fb",), ("~root",)]:
            with self.assertRaises(StoreError, msg=parts):
                safe_child(base, *parts)

    def test_symlinks_out_of_storage_are_refused(self):
        base = self.tmp / "campaigns"
        outside = self.tmp.parent / (self.tmp.name + "-outside")
        outside.mkdir()
        try:
            os.symlink(outside, base / "sneaky")
            with self.assertRaises(StoreError):
                safe_child(base, "sneaky", "x.json")
        finally:
            outside.rmdir()

    def test_campaign_store_rejects_traversal_ids(self):
        for cid in ["../projects", "../../etc/passwd", "0123456789abcdef/../x"]:
            with self.assertRaises(StoreError):
                self.campaigns.get(cid)
            with self.assertRaises(StoreError):
                self.campaigns.delete(cid)
            with self.assertRaises(StoreError):
                self.campaigns.restore(cid)


if __name__ == "__main__":
    unittest.main()
