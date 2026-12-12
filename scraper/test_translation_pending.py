"""Offline regressions for the private media translation handoff."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent_verify_candidates
import translation_pending

TODAY = "2026-12-11"
EVENT = {
    "id": "mi-52c857",
    "brand": "miffy",
    "type": "popup",
    "country": "JP",
    "city": "Nara",
    "title": "miffy style POP UP STORE",
    "locationName": "近鉄百貨店 奈良店",
    "startDate": "2026-12-18",
    "endDate": "2027-01-04",
    "needReservation": False,
    "hasLimitedGoods": True,
    "sourceType": "media",
    "sourceTitle": "奈良店で再び開催",
    "sourceUrl": "https://example.com/nara-popup",
    "createdAt": TODAY,
}


class MediaTranslationPendingTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "pending.json"
        self.log = self.path.with_name(f"scrape-{TODAY}.log")

    def write(self, events):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            translation_pending.write_pending(TODAY, events, path=self.path)
        return output.getvalue().strip()

    def test_exact_identity_is_preserved_without_unverified_display(self):
        second_venue = dict(EVENT, id="mi-ac936a", locationName="京都髙島屋")
        self.write([
            dict(EVENT, titleZh="未審稿", displaySourceHash="old", unexpected="ignored"),
            dict(EVENT, id="mi-ffd14a"),
            second_venue,
            dict(EVENT, sourceUrl="https://www.google.com/search?q=popup"),
            dict(EVENT, brand="chiikawa", id="ch-ffd14a"),
        ])
        rows, marker = translation_pending.read_pending(TODAY, path=self.path)
        self.assertEqual(rows, [EVENT, second_venue])
        self.assertIn(f"date={TODAY} staged=2 cap=26", marker)
        self.assertEqual(translation_pending.read_pending("2026-12-12", path=self.path), ([], None))

    def test_batch_rotation_and_cap(self):
        self.write([dict(EVENT, sourceUrl=f"https://example.com/{number}") for number in range(41)])
        rows, _ = translation_pending.read_pending(TODAY, path=self.path)
        self.assertEqual(len(rows), 26)
        self.write([])
        rows, marker = translation_pending.read_pending(TODAY, path=self.path)
        self.assertEqual(rows, [])
        self.assertIn("staged=0", marker)

    def test_previous_batch_retains_its_marker_and_hides_retired_rows(self):
        retired = dict(EVENT, brand="chiikawa", id="ch-old")
        raw = json.dumps({"date": TODAY, "events": [EVENT, retired]}).encode("utf-8")
        self.path.write_bytes(raw)
        rows, marker = translation_pending.read_pending(TODAY, path=self.path)
        self.assertEqual(rows, [EVENT])
        self.assertEqual(marker, f"media_translation_pending date={TODAY} staged=2 cap=39 digest={hashlib.sha256(raw).hexdigest()}")

    def test_only_latest_completed_attempt_can_supply_rows(self):
        marker = self.write([EVENT])
        finished = (
            f"========== START {TODAY} 16:00:00 ==========\n{marker}\n"
            "SCRAPE EXIT CODE: 0\nDAILY EXIT CODE: 0\n"
        )
        with mock.patch.object(
            translation_pending, "read_pending",
            side_effect=lambda today: self.read(todays_date=today),
        ):
            self.log.write_text(finished, encoding="utf-8")
            self.assertEqual(
                agent_verify_candidates.load_media_translations(TODAY, self.log),
                [EVENT],
            )
            self.log.write_text(
                finished + f"========== START {TODAY} 17:00:00 ==========\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                agent_verify_candidates.load_media_translations(TODAY, self.log)
            self.log.write_text(finished, encoding="utf-8")
            self.write([dict(EVENT, locationName="另一場館")])
            with self.assertRaises(ValueError):
                agent_verify_candidates.load_media_translations(TODAY, self.log)

    def read(self, todays_date):
        return self.original_read(todays_date, path=self.path)

    original_read = staticmethod(translation_pending.read_pending)

    def test_default_candidate_cli_remains_unchanged(self):
        output = io.StringIO()
        with (
            contextlib.redirect_stdout(output),
            mock.patch.object(agent_verify_candidates, "load_events", return_value=[]),
            mock.patch.object(agent_verify_candidates, "build_candidates", return_value=[]),
            mock.patch.object(translation_pending, "read_pending", side_effect=AssertionError),
            mock.patch("sys.argv", ["agent_verify_candidates.py", "--format", "json"]),
        ):
            self.assertEqual(agent_verify_candidates.main(), 0)
        self.assertEqual(json.loads(output.getvalue()), [])


if __name__ == "__main__":
    unittest.main()
