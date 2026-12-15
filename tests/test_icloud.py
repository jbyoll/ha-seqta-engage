"""Tests for icloud.py: reading WebDAV replies and deciding what to write."""

import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

# icloud.py and ics.py have no Home Assistant imports: load them directly.
sys.path.insert(0, str(Path(__file__).parents[1] / "custom_components" / "seqta_engage"))
import icloud

MELBOURNE = timezone(timedelta(hours=11))


def event(uid, summary="Maths", **kw):
    base = {
        "start": datetime(2026, 12, 8, 9, tzinfo=MELBOURNE),
        "end": datetime(2026, 12, 8, 10, tzinfo=MELBOURNE),
        "summary": summary,
        "description": None,
        "location": None,
        "uid": uid,
    }
    return SimpleNamespace(**(base | kw))


REPLY = b"""<?xml version="1.0" encoding="UTF-8"?>
<multistatus xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">
 <response><href>/123/calendars/home/a.ics</href>
  <propstat><prop><C:calendar-data>BEGIN:VCALENDAR\r
BEGIN:VEVENT\r
UID:one@x\r
X-HA-SYNC:abc\r
END:VEVENT\r
END:VCALENDAR\r
</C:calendar-data></prop><status>HTTP/1.1 200 OK</status></propstat>
 </response>
 <response><href>/123/calendars/home/typed.ics</href>
  <propstat><prop><C:calendar-data>BEGIN:VCALENDAR\r
BEGIN:VEVENT\r
UID:typed-by-hand\r
END:VEVENT\r
END:VCALENDAR\r
</C:calendar-data></prop><status>HTTP/1.1 200 OK</status></propstat>
  <propstat><prop><getetag/></prop><status>HTTP/1.1 404 Not Found</status></propstat>
 </response>
</multistatus>"""


class Replies(unittest.TestCase):
    def test_multistatus_keeps_only_found_properties(self):
        rows = icloud.multistatus(REPLY)
        self.assertEqual([href for href, _ in rows], [
            "/123/calendars/home/a.ics", "/123/calendars/home/typed.ics"])
        self.assertNotIn("{DAV:}getetag", rows[1][1])

    def test_ics_property_reads_folded_lines(self):
        text = "BEGIN:VEVENT\r\nSUMMARY:Long\r\n  title\r\nUID;X=1:abc\r\n"
        self.assertEqual(icloud.ics_property(text, "SUMMARY"), "Long title")
        self.assertEqual(icloud.ics_property(text, "UID"), "abc")
        self.assertIsNone(icloud.ics_property(text, "LOCATION"))


class Plan(unittest.TestCase):
    def test_render_tags_each_event_with_a_stable_fingerprint(self):
        a = icloud.render([event("x")], "s")[0]
        b = icloud.render([event("x")], "s")[0]
        self.assertEqual(a.uid, "x@s")
        self.assertTrue(a.tag)
        self.assertEqual(a.tag, b.tag)  # same event, same tag (time stamp aside)
        self.assertIn(f"X-HA-SYNC:{a.tag}", a.body)
        changed = icloud.render([event("x", summary="English")], "s")[0]
        self.assertNotEqual(a.tag, changed.tag)

    def test_only_new_and_changed_events_are_written(self):
        same, moved, new = icloud.render(
            [event("same"), event("moved", summary="Art"), event("new")], "s"
        )
        existing = {
            "same@s": {"href": "/c/1.ics", "tag": same.tag},
            "moved@s": {"href": "/c/2.ics", "tag": "old"},
            "gone@s": {"href": "/c/3.ics", "tag": "old"},
        }
        writes, deletes = icloud.plan([same, moved, new], existing)
        self.assertEqual([w.uid for w in writes], ["moved@s", "new@s"])
        self.assertEqual(deletes, ["/c/3.ics"])

    def test_all_day_events_render(self):
        item = icloud.render(
            [event("bye", start=date(2026, 12, 15), end=date(2026, 12, 16))], "s"
        )[0]
        self.assertIn("DTSTART;VALUE=DATE:20261215", item.body)

    def test_file_names_are_safe(self):
        name = icloud.file_name("2026-12-08-0855-Maths & English@e-1.seqta_engage")
        self.assertRegex(name, r"^[0-9a-f]{40}\.ics$")


if __name__ == "__main__":
    unittest.main()
