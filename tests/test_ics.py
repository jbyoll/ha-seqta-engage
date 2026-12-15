"""Tests for ics.py, the .ics writer behind the calendar feed."""

import sys
import unittest
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

# ics.py has no Home Assistant imports, so load it straight from its folder.
sys.path.insert(0, str(Path(__file__).parents[1] / "custom_components" / "seqta_engage"))
import ics

MELBOURNE = timezone(timedelta(hours=11))  # daylight saving time
NOW = datetime(2026, 12, 15, 1, 0, tzinfo=UTC)


def event(**kw):
    """An event with the attributes Home Assistant's CalendarEvent has."""
    base = {"description": None, "location": None, "uid": "x"}
    return SimpleNamespace(**(base | kw))


def unfold(text: str) -> list[str]:
    """Join folded lines back together, as a calendar app does."""
    return text.replace("\r\n ", "").split("\r\n")


class BuildCalendar(unittest.TestCase):
    def test_timed_event_is_written_in_utc(self):
        out = ics.build_calendar(
            "Alex timetable",
            [
                event(
                    start=datetime(2026, 12, 15, 8, 55, tzinfo=MELBOURNE),
                    end=datetime(2026, 12, 15, 9, 45, tzinfo=MELBOURNE),
                    summary="Maths",
                    location="B12",
                    description="Ms Smith\nPeriod 1",
                    uid="2026-12-15-0855-Maths",
                )
            ],
            "e1-7.seqta_engage",
            NOW,
        )
        lines = unfold(out)
        self.assertEqual(lines[0], "BEGIN:VCALENDAR")
        self.assertIn("X-WR-CALNAME:Alex timetable", lines)
        self.assertIn("DTSTART:20261214T215500Z", lines)  # 08:55 AEDT
        self.assertIn("DTEND:20261214T224500Z", lines)
        self.assertIn("UID:2026-12-15-0855-Maths@e1-7.seqta_engage", lines)
        self.assertIn("DTSTAMP:20261215T010000Z", lines)
        self.assertIn("LOCATION:B12", lines)
        self.assertIn("DESCRIPTION:Ms Smith\\nPeriod 1", lines)
        # Every line ends in CRLF, the last one too.
        self.assertTrue(out.endswith("END:VCALENDAR\r\n"))
        self.assertNotIn("\n", out.replace("\r\n", ""))

    def test_all_day_event_uses_dates(self):
        out = ics.build_calendar(
            "x",
            [event(start=date(2026, 12, 15), end=date(2026, 12, 16), summary="Bye")],
            "s",
            NOW,
        )
        lines = unfold(out)
        self.assertIn("DTSTART;VALUE=DATE:20261215", lines)
        self.assertIn("DTEND;VALUE=DATE:20261216", lines)
        # No location or description lines when there is nothing to say.
        self.assertFalse(any(x.startswith(("LOCATION", "DESCRIPTION")) for x in lines))

    def test_special_characters_are_escaped(self):
        out = ics.build_calendar(
            "a, b",
            [
                event(
                    start=date(2026, 12, 15),
                    end=date(2026, 12, 16),
                    summary="Sports uniform - Day A: Maths, English; PE \\ Art",
                )
            ],
            "s",
            NOW,
        )
        lines = unfold(out)
        self.assertIn("X-WR-CALNAME:a\\, b", lines)
        self.assertIn(
            "SUMMARY:Sports uniform - Day A: Maths\\, English\\; PE \\\\ Art", lines
        )

    def test_long_lines_fold_at_75_bytes_without_splitting_characters(self):
        text = "Résumé ✏️ " * 30  # accents and an emoji, well over 75 bytes
        out = ics.build_calendar(
            "x",
            [event(start=date(2026, 12, 15), end=date(2026, 12, 16), summary=text)],
            "s",
            NOW,
        )
        for line in out.split("\r\n"):
            self.assertLessEqual(len(line.encode("utf-8")), 75)
        # Folding is undone exactly by the reader.
        self.assertIn(f"SUMMARY:{text}", unfold(out))

    def test_folding_never_splits_an_escape(self):
        text = "a," * 60  # every comma becomes "\,"
        out = ics.build_calendar(
            "x",
            [event(start=date(2026, 12, 15), end=date(2026, 12, 16), summary=text)],
            "s",
            NOW,
        )
        for line in out.split("\r\n"):
            # A piece never ends in the first half of an escape.
            self.assertFalse(line.endswith("\\") and not line.endswith("\\\\"))
            self.assertLessEqual(len(line.encode("utf-8")), 75)
        self.assertIn("SUMMARY:" + "a\\," * 60, unfold(out))

    def test_map_pin_and_alert(self):
        game = event(
            start=datetime(2026, 12, 8, 16, 30, tzinfo=MELBOURNE),
            end=datetime(2026, 12, 8, 17, 20, tzinfo=MELBOURNE),
            summary="A v B",
            location='Court 1, 15 "Old" Rd',
            geo=(-37.75, 145.31),
        )
        bye = event(start=date(2026, 12, 15), end=date(2026, 12, 16), summary="Bye")
        lines = unfold(ics.build_calendar("x", [game, bye], "s", NOW, alarm_minutes=30))
        self.assertIn("GEO:-37.75;145.31", lines)
        self.assertIn(
            "X-APPLE-STRUCTURED-LOCATION;VALUE=URI;X-APPLE-RADIUS=100;"
            "X-TITLE=\"Court 1, 15 'Old' Rd\":geo:-37.75,145.31",
            lines,
        )
        # One alert, on the game only: never on all-day entries.
        self.assertEqual(lines.count("TRIGGER:-PT30M"), 1)
        self.assertLess(lines.index("TRIGGER:-PT30M"), lines.index("SUMMARY:Bye"))

    def test_no_alert_unless_asked(self):
        out = ics.build_calendar(
            "x",
            [
                event(
                    start=datetime(2026, 12, 8, 9, tzinfo=MELBOURNE),
                    end=datetime(2026, 12, 8, 10, tzinfo=MELBOURNE),
                    summary="Maths",
                )
            ],
            "s",
            NOW,
        )
        self.assertNotIn("VALARM", out)
        self.assertNotIn("GEO", out)

    def test_timed_event_without_zone_is_refused(self):
        with self.assertRaises(ValueError):
            ics.build_calendar(
                "x",
                [event(start=datetime(2026, 12, 15, 9), end=datetime(2026, 12, 15, 10), summary="x")],
                "s",
                NOW,
            )


if __name__ == "__main__":
    unittest.main()
