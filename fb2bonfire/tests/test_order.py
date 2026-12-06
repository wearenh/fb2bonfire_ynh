"""Full archive is oldest-first (2.3.0). The trial is still the newest posts.

Run with the others: python3 -m unittest discover -s tests
"""
import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import fb_to_bonfire as conv  # noqa: E402

ACTOR = "https://bonfire.example/pub/person/01TEST"


def fb_item(ts: int, text: str) -> dict:
    return {"timestamp": ts, "data": [{"post": text}]}


def act(published: str, kind: str | None = None) -> dict:
    attachment = []
    if kind:
        mime = "image/jpeg" if kind == "Image" else "video/mp4"
        attachment = [{"type": kind, "mediaType": mime, "url": "/x", "name": None}]
    return {"published": published, "object": {"attachment": attachment}}


class FullArchiveOrder(unittest.TestCase):
    def _convert(self, items: list[dict], trial: int = 3) -> Path:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        posts = root / "posts.json"
        posts.write_text(json.dumps(items), encoding="utf-8")
        out = root / "out"
        code = conv.main([
            "--posts", str(posts),
            "--actor", ACTOR,
            "--out", str(out),
            "--trial", str(trial),
            "--no-convert",
        ])
        report = (out / "report.json").read_text(encoding="utf-8") if (out / "report.json").exists() else ""
        self.assertEqual(code, 0, report)
        return out

    def test_full_archive_oldest_first_and_trial_is_newest(self):
        # Deliberately not sorted in the Facebook file.
        out = self._convert([
            fb_item(1_600_000_000, "middle"),
            fb_item(1_700_000_000, "newest"),
            fb_item(1_500_000_000, "oldest"),
            fb_item(1_650_000_000, "newer"),
            fb_item(1_550_000_000, "older"),
        ])
        outbox = json.loads((out / "outbox.json").read_text(encoding="utf-8"))
        published = [a["published"] for a in outbox["orderedItems"]]
        texts = [a["object"]["source"]["content"] for a in outbox["orderedItems"]]
        self.assertEqual(published, sorted(published))
        self.assertIn("oldest", texts[0])
        self.assertIn("newest", texts[-1])
        self.assertLess(published[0], published[-1])

        with zipfile.ZipFile(out / "bonfire_archive.zip") as z:
            self.assertIn("outbox.json", z.namelist())
            zbox = json.loads(z.read("outbox.json"))
        z_published = [a["published"] for a in zbox["orderedItems"]]
        self.assertEqual(z_published, published)
        self.assertEqual(conv.check_zip(out / "bonfire_archive.zip"), [])

        for item in outbox["orderedItems"]:
            self.assertTrue(item["id"].startswith(conv.DEFAULT_ID_ORIGIN + "/"))
            self.assertTrue(item["object"]["id"].startswith(conv.DEFAULT_ID_ORIGIN + "/objects/"))

        report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["order"], "oldest_first")
        self.assertEqual(report["date_range"], [published[0], published[-1]])

        trial = json.loads((out / "trial_outbox.json").read_text(encoding="utf-8"))
        trial_published = [a["published"] for a in trial["orderedItems"]]
        self.assertEqual(len(trial_published), 3)
        self.assertEqual(trial_published, sorted(trial_published, reverse=True))
        self.assertEqual(trial_published[0], published[-1])
        full_ids = {a["object"]["id"] for a in outbox["orderedItems"]}
        trial_ids = {a["object"]["id"] for a in trial["orderedItems"]}
        self.assertTrue(trial_ids.isdisjoint(full_ids))

    def test_equal_timestamps_keep_facebook_order(self):
        out = self._convert([
            fb_item(1_600_000_000, "first"),
            fb_item(1_600_000_000, "second"),
            fb_item(1_500_000_000, "before"),
        ], trial=0)
        texts = [
            a["object"]["source"]["content"]
            for a in json.loads((out / "outbox.json").read_text(encoding="utf-8"))["orderedItems"]
        ]
        self.assertIn("before", texts[0])
        self.assertIn("first", texts[1])
        self.assertIn("second", texts[2])


class TrialSelection(unittest.TestCase):
    def test_pick_trial_uses_newest_whatever_the_input_order(self):
        # Oldest-first input, as the full archive is after 2.3.0. The three
        # newest are text; an older photo and video must still be swapped in.
        items = [
            act("2020-01-01T00:00:00.000Z", "Image"),
            act("2020-06-01T00:00:00.000Z", "Video"),
            act("2022-01-01T00:00:00.000Z"),
            act("2023-01-01T00:00:00.000Z"),
            act("2024-01-01T00:00:00.000Z"),
        ]
        trial = conv.pick_trial(items, 3)
        published = [a["published"] for a in trial]
        self.assertEqual(published, sorted(published, reverse=True))
        self.assertEqual(published[0], "2024-01-01T00:00:00.000Z")
        kinds = {att["type"] for a in trial for att in a["object"]["attachment"]}
        self.assertEqual(kinds, {"Image", "Video"})
        # The newest text post stays; the two older text posts are the ones replaced.
        self.assertIn("2024-01-01T00:00:00.000Z", published)
        self.assertNotIn("2023-01-01T00:00:00.000Z", published)
        self.assertNotIn("2022-01-01T00:00:00.000Z", published)

    def test_pick_trial_empty(self):
        self.assertEqual(conv.pick_trial([], 3), [])
        self.assertEqual(conv.pick_trial([act("2020-01-01T00:00:00.000Z")], 0), [])


if __name__ == "__main__":
    unittest.main()
