"""Tests for model.py, using made-up rows in the shape SEQTA sends."""

import sys
import unittest
from datetime import date, datetime, time
from pathlib import Path

# model.py has no Home Assistant imports, so load it straight from its folder
# (importing the package itself would need Home Assistant installed).
sys.path.insert(0, str(Path(__file__).parents[1] / "custom_components" / "seqta_engage"))
import model

DAY = "2026-12-02"
# from|until|period|description|room|staff, deliberately out of order. The
# junior ("(J)") times are wrong in the way a real school's SEQTA had them:
# homegroup runs all morning and period 5 swallows period 6.
ROWS = """14:40|15:30|Period 6 (J)|HEALTH|Room 12|Ms Green
11:10|12:00|Period 3 (J)|ENGLISH|Room 12|Ms Green
09:55|10:45|Period 2 (J)|SPORTS|Oval|Mr Black
13:50|15:30|Period 5 (J)|MATHEMATICS|Room 12|Ms Green
12:00|12:50|Period 4 (J)|ENGLISH|Room 12|Ms Green
08:40|12:50|Home Group am (J)|HOMEGROUP|Room 12|Ms Green
09:05|09:55|Period 1 (J)|SPORTS|Oval|Mr Black"""
FIXES = """Home Group am (J) = 08:40-08:55
Period 1 (J) = 08:55-09:45
Period 2 (J) = 09:45-10:35
Period 3 (J) = 11:00-11:50
Period 4 (J) = 11:50-12:40
Period 5 (J) = 13:50-14:40
period 6 (j)  =  14:40 - 15:30"""


def rows(text=ROWS, day=DAY):
    keys = ("from", "until", "period", "description", "room", "staff")
    return [
        dict(zip(keys, line.split("|")), date=day, type="class")
        for line in text.splitlines()
    ]


def build(**kwargs):
    kwargs.setdefault("period_times", model.parse_period_times(FIXES))
    kwargs.setdefault("sport", model.sport_pattern("PE, Sport, Sports"))
    return model.build_days(rows(), {DAY: ["Day C"]}, **kwargs)[date(2026, 12, 2)]


class PeriodTimes(unittest.TestCase):
    def test_reads_lines_and_ignores_case_and_spacing(self):
        times = model.parse_period_times(FIXES + "\n\n")
        self.assertEqual(times["period 1 (j)"], (time(8, 55), time(9, 45)))
        self.assertEqual(times["period 6 (j)"], (time(14, 40), time(15, 30)))

    def test_empty_text_means_no_fixes(self):
        self.assertEqual(model.parse_period_times(""), {})
        self.assertEqual(model.parse_period_times(None), {})

    def test_bad_lines_are_refused(self):
        for line in ("Period 1", "Period 1 = 9-10", "P1 = 10:00-09:00", "P1 = 25:00-26:00"):
            with self.assertRaises(ValueError, msg=line):
                model.parse_period_times(line)


class SportKeywords(unittest.TestCase):
    def test_whole_words_only(self):
        sport = model.sport_pattern("PE, Sport, Physical Education")
        self.assertTrue(sport.search("PE"))
        self.assertTrue(sport.search("Year 5 pe -"))
        self.assertTrue(sport.search("PHYSICAL EDUCATION"))
        self.assertFalse(sport.search("PERFORMING ARTS"))
        self.assertFalse(sport.search("OPERA"))
        self.assertFalse(sport.search("TRANSPORT"))

    def test_empty_list_turns_the_check_off(self):
        self.assertIsNone(model.sport_pattern(" , "))
        self.assertFalse(build(sport=None).sport)


class BuildDays(unittest.TestCase):
    def test_lessons_in_time_order_with_fixed_times(self):
        day = build()
        self.assertEqual(
            [(f"{x.start:%H:%M}", f"{x.end:%H:%M}", x.subject) for x in day.lessons],
            [
                ("08:40", "08:55", "Homegroup"),
                ("08:55", "10:35", "Sports"),       # periods 1 + 2 joined
                ("11:00", "12:40", "English"),      # periods 3 + 4 joined
                ("13:50", "14:40", "Mathematics"),
                ("14:40", "15:30", "Health"),
            ],
        )

    def test_without_fixes_seqta_times_are_used(self):
        day = build(period_times={})
        first = day.lessons[0]
        self.assertEqual((first.subject, first.start, first.end),
                         ("Homegroup", time(8, 40), time(12, 50)))

    def test_summary_fields(self):
        day = build()
        self.assertEqual(day.cycle, "Day C")
        self.assertTrue(day.sport)
        # Homegroup is not a subject, and repeats appear once.
        self.assertEqual(day.subjects, ["Sports", "English", "Mathematics", "Health"])
        self.assertTrue(day.lessons[0].homegroup)
        self.assertEqual(day.lessons[1].room, "Oval")
        self.assertEqual(day.lessons[1].teacher, "Mr Black")

    def test_same_subject_with_a_gap_or_other_room_stays_separate(self):
        text = ("09:00|10:00|P1|MATHS|R1|A\n"
                "10:00|11:00|P2|MATHS|R2|A\n"   # other room
                "11:30|12:30|P3|MATHS|R2|A")    # gap
        days = model.build_days(rows(text), {})
        self.assertEqual(len(days[date(2026, 12, 2)].lessons), 3)

    def test_short_capital_names_are_kept(self):
        text = "09:00|10:00|P1|PE|Gym|A\n10:00|11:00|P2|CHAPEL-|Hall|B"
        day = model.build_days(rows(text), {})[date(2026, 12, 2)]
        self.assertEqual(day.subjects, ["PE", "Chapel"])
        self.assertEqual(day.cycle, "")

    def test_only_class_rows_count(self):
        items = rows() + [{"type": "event", "date": DAY, "description": "Assembly"}]
        self.assertEqual(len(model.build_days(items, {})), 1)

    def test_malformed_row_fails_loudly(self):
        with self.assertRaises(KeyError):
            model.build_days([{"type": "class", "date": DAY}], {})


class Assignments(unittest.TestCase):
    def test_sorted_and_undated_rows_skipped(self):
        found = model.parse_assignments([
            {"id": 7, "title": " Volcano report ", "subject": "SCIENCE", "due": "2027-03-10T00:00:00"},
            {"id": 8, "title": "No date yet", "due": None},
            {"id": 9, "title": "Spelling", "code": "ENG7", "due": "2027-03-01"},
        ])
        self.assertEqual([(a.uid, a.title, a.subject, a.due) for a in found], [
            ("9", "Spelling", "ENG7", date(2027, 3, 1)),
            ("7", "Volcano report", "SCIENCE", date(2027, 3, 10)),
        ])


REPORT_ROWS = (
    {"uuid": "old", "types": "Semester 1", "terms": "2026S1Jun", "year": "Y06",
     "created_date": "2026-06-25 21:24:22.682561+10",
     "filename": "123!!2026 S1-Lee_Sam!.pdf"},
    {"uuid": "new", "types": "Semester 2", "terms": "2026S2Jun", "year": "Y06",
     "created_date": "2026-12-10 16:44:15.811616+11"},
    {"uuid": "", "types": "Semester 2"},                      # cannot be downloaded
    {"uuid": "bare", "created_date": "not a date"},
)


class Reports(unittest.TestCase):
    def test_newest_first_and_rows_without_uuid_skipped(self):
        found = model.parse_reports(list(REPORT_ROWS))
        self.assertEqual([r.uuid for r in found], ["new", "old", "bare"])
        self.assertEqual(found[0].title, "2026 Semester 2")
        self.assertEqual(found[0].year_level, "Y06")
        self.assertEqual(found[0].published.date(), date(2026, 12, 10))

    def test_file_name_is_tidy_and_never_seqtas_own(self):
        found = model.parse_reports(list(REPORT_ROWS))
        self.assertEqual(found[0].filename, "2026 Semester 2 - Y06 (2026-12-10).pdf")
        self.assertNotIn("Lee", found[1].filename)
        # A row with almost nothing still gets a usable name.
        self.assertEqual(found[2].filename, "Report.pdf")

    def test_unsafe_characters_are_replaced(self):
        report = model.parse_reports([{"uuid": "x", "types": "Term 3/4: Interim?"}])[0]
        self.assertEqual(report.filename, "Term 3_4_ Interim.pdf")


class Ledger(unittest.TestCase):
    def test_old_onedrive_only_entries_move_under_onedrive(self):
        old = {"u1": {"path": "Apps/Home Assistant/School Reports/Sam/a.pdf", "at": "t"}}
        self.assertEqual(model.upgrade_ledger(old), {
            "u1": {"onedrive": {"path": "Apps/Home Assistant/School Reports/Sam/a.pdf", "at": "t"}},
        })

    def test_current_shape_is_kept(self):
        now = {"u1": {"folder": {"path": "/media/r/a.pdf", "at": "t"},
                      "onedrive": {"path": "Apps/x/a.pdf", "at": "t"}}}
        self.assertEqual(model.upgrade_ledger(now), now)

    def test_nothing_saved_or_rubbish_gives_an_empty_ledger(self):
        self.assertEqual(model.upgrade_ledger(None), {})
        self.assertEqual(model.upgrade_ledger(["x"]), {})
        self.assertEqual(model.upgrade_ledger({"u1": "bad", "u2": {"folder": "bad"}}), {"u2": {}})


class Names(unittest.TestCase):
    def test_first_name_unless_shared(self):
        names = model.display_names([(1, "Sam Lee"), (2, "Kim Lee"), (3, "Sam Wong")])
        self.assertEqual(names, {1: "Sam Lee", 2: "Kim", 3: "Sam Wong"})


class Lookups(unittest.TestCase):
    def setUp(self):
        self.days = {date(2026, 12, 2): build()}
        later = model.build_days(rows("09:00|10:00|P1|ART|R1|A", "2026-12-07"), {})
        self.days.update(later)

    def at(self, hour, minute, day=2):
        return datetime(2026, 12, day, hour, minute)

    def test_current_lesson(self):
        self.assertEqual(model.lesson_at(self.days, self.at(9, 0)).subject, "Sports")
        # The end time belongs to the next lesson, and recess has no lesson.
        self.assertEqual(model.lesson_at(self.days, self.at(14, 40)).subject, "Health")
        self.assertIsNone(model.lesson_at(self.days, self.at(10, 45)))
        self.assertIsNone(model.lesson_at(self.days, self.at(9, 0, day=3)))

    def test_next_lesson_today_then_a_later_day(self):
        self.assertEqual(model.next_lesson(self.days, self.at(7, 0)).subject, "Homegroup")
        self.assertEqual(model.next_lesson(self.days, self.at(10, 45)).subject, "English")
        after_school = model.next_lesson(self.days, self.at(16, 0))
        self.assertEqual((after_school.subject, after_school.day), ("Art", date(2026, 12, 7)))
        self.assertIsNone(model.next_lesson(self.days, self.at(16, 0, day=7)))

    def test_next_school_day_is_after_today(self):
        self.assertEqual(model.next_school_day(self.days, date(2026, 12, 2)).day,
                         date(2026, 12, 7))
        self.assertIsNone(model.next_school_day(self.days, date(2026, 12, 7)))


class PartialReply(unittest.TestCase):
    TODAY = date(2026, 12, 1)

    def days(self, *numbers):
        return {date(2026, 12, n) for n in numbers}

    def test_same_or_slightly_changed_days_are_fine(self):
        old = self.days(1, 2, 3, 4, 7, 8, 9)
        self.assertFalse(model.looks_partial(old, old, self.TODAY))
        self.assertFalse(model.looks_partial(old, self.days(1, 2, 3, 4, 7), self.TODAY))

    def test_losing_most_days_or_all_days_is_suspect(self):
        old = self.days(1, 2, 3, 4, 7, 8, 9)
        self.assertTrue(model.looks_partial(old, self.days(1, 2), self.TODAY))
        self.assertTrue(model.looks_partial(self.days(1), set(), self.TODAY))

    def test_past_days_and_first_reply_do_not_count(self):
        # Everything we knew is in the past: nothing to compare against.
        self.assertFalse(model.looks_partial(self.days(1, 2, 3), set(), date(2026, 12, 20)))
        self.assertFalse(model.looks_partial(set(), self.days(1, 2), self.TODAY))
        # A term's last few days dropping off is not "partial".
        self.assertFalse(model.looks_partial(self.days(1, 2, 3), self.days(1), self.TODAY))


if __name__ == "__main__":
    unittest.main()
