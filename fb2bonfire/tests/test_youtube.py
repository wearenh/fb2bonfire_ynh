"""Tests for the 2.2.0 YouTube link rewrite. Run: python3 -m unittest discover -s tests"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fb_to_bonfire as f  # noqa: E402

W = "https://www.youtube.com/watch?v=JaKuo6w9TnA"


class NormalizeYouTube(unittest.TestCase):
    def test_short_and_variants(self):
        for url in [
            "https://youtu.be/JaKuo6w9TnA",
            "http://youtu.be/JaKuo6w9TnA",
            "https://youtu.be/JaKuo6w9TnA?si=AbCdEf",
            "https://www.youtube.com/shorts/JaKuo6w9TnA",
            "https://youtube.com/shorts/JaKuo6w9TnA?feature=share",
            "https://m.youtube.com/watch?v=JaKuo6w9TnA",
            "https://m.youtube.com/watch?feature=youtu.be&v=JaKuo6w9TnA",
            "https://youtube.com/embed/JaKuo6w9TnA",
            "https://www.youtube.com/embed/JaKuo6w9TnA/",
            "http://www.youtube.com/watch?v=JaKuo6w9TnA&feature=share",
        ]:
            self.assertEqual(f.normalize_youtube_url(url), W, url)

    def test_keeps_timestamp(self):
        self.assertEqual(f.normalize_youtube_url("https://youtu.be/JaKuo6w9TnA?t=42&si=x"), W + "&t=42")

    def test_full_https_www_unchanged(self):
        u = "https://www.youtube.com/watch?v=JaKuo6w9TnA&feature=share"
        self.assertEqual(f.normalize_youtube_url(u), u)

    def test_other_urls_unchanged(self):
        for u in ["http://www.youtube.com/user/someone", "https://youtu.be/abc",
                  "https://www.youtube.com/attribution_link?a=x&u=%2Fwatch",
                  "https://example.com/youtu.be/JaKuo6w9TnA", "https://music.youtube.com/watch?v=JaKuo6w9TnA"]:
            self.assertEqual(f.normalize_youtube_url(u), u)

    def test_html_and_markdown(self):
        h, m = f.text_to_html_and_markdown("Watch https://youtu.be/JaKuo6w9TnA.")
        self.assertIn(f'<a href="{W}">{W}</a>.', h)
        self.assertEqual(m, f"Watch [{W}]({W}).\n")
        self.assertNotIn("youtu.be", h + m)

    def test_ids_do_not_depend_on_text(self):
        item = {"timestamp": 1721854258, "data": [{"post": "https://youtu.be/JaKuo6w9TnA"}]}
        a = f.build_create(item, actor="https://h.example/pub/person/X", visibility="public",
                           id_origin=f.DEFAULT_ID_ORIGIN, id_key="fb|actor|" + f.item_fingerprint(item) + "|1")
        self.assertEqual(a["object"]["source"]["content"], f"[{W}]({W})\n")
        # the id is computed from id_key only (raw Facebook item), not from the rewritten text
        self.assertTrue(a["object"]["id"].startswith(f.DEFAULT_ID_ORIGIN + "/objects/"))
        b = f.build_create({**item, "data": [{"post": "other"}]}, actor="https://h.example/pub/person/X",
                           visibility="public", id_origin=f.DEFAULT_ID_ORIGIN,
                           id_key="fb|actor|" + f.item_fingerprint(item) + "|1")
        self.assertEqual(a["object"]["id"], b["object"]["id"])

    def test_rewrite_in_text(self):
        self.assertEqual(f.rewrite_youtube_in_text("[https://youtu.be/JaKuo6w9TnA](https://youtu.be/JaKuo6w9TnA)"),
                         f"[{W}]({W})")


if __name__ == "__main__":
    unittest.main()
