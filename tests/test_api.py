"""Tests for api.py against a fake SEQTA site (no network)."""

import sys
import unittest
from datetime import date
from pathlib import Path

import aiohttp

# api.py has no Home Assistant imports, so load it straight from its folder.
sys.path.insert(0, str(Path(__file__).parents[1] / "custom_components" / "seqta_engage"))
import api


class FakeReply:
    """What `async with session.post(...)` hands back."""

    def __init__(self, status, body):
        self.status, self._body = status, body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self, content_type=None):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body

    async def read(self):
        return self._body


class FakeJar:
    def __init__(self):
        self.cleared = 0

    def clear(self):
        self.cleared += 1


class FakeSeqta:
    """A pretend school site with one parent login and two children."""

    def __init__(self):
        self.cookie_jar = FakeJar()
        self.calls = []            # (path, body) of every request
        self.password = "right"
        self.basic = True          # False = single sign-on only
        self.signed_in = False
        self.expire_once = False   # next data call says "not signed in"
        self.http_status = 200
        self.raise_error = None
        self.file_bytes = b"%PDF-1.7 pretend report"

    def post(self, url, json=None, timeout=None):
        path = url.split("/seqta/parent/")[1]
        self.calls.append((path, json))
        if self.raise_error:
            raise self.raise_error
        if self.http_status != 200:
            return FakeReply(self.http_status, {})
        if path == "login":
            if not json:
                return FakeReply(200, {"status": "200", "payload": {"basic": self.basic}})
            self.signed_in = json["password"] == self.password
            status = "200" if self.signed_in else "401"
            return FakeReply(200, {"status": status, "payload": {}})
        if not self.signed_in or self.expire_once:
            self.expire_once = False
            self.signed_in = False
            return FakeReply(200, {"status": "401"})
        if path == "load/subjects":
            payload = [{"name": "Sam Lee", "terms": []}]
        elif path == "assessment/list/past":
            payload = {"feedback": [{"id": 5, "metaclassID": json["metaclass"]}], "pending": None}
        elif path == "assessment/get":
            payload = {"engagement": {"feedbackComment": "Well done"}}
        elif path == "load/reports":
            payload = [{"uuid": "abc-123", "types": "Semester 2"}]
        elif path == "load/timetable" and json.get("list"):
            payload = [{"id": 11, "name": " Sam Lee "}, {"id": 12, "name": "Kim Lee"}]
        elif path == "load/timetable":
            payload = {"items": [{"type": "class", "student": json["student"]}],
                       "cycles": {"2026-12-02": ["Day C"]}}
        else:
            payload = [{"id": 1, "title": "Essay", "due": "2027-03-01"}]
        return FakeReply(200, {"status": "200", "payload": payload})


    def get(self, url, params=None, timeout=None):
        """A report file: the PDF when signed in, a login page when not."""
        self.calls.append((url.split("/seqta/parent/")[1], params))
        if self.http_status != 200:
            return FakeReply(self.http_status, b"")
        if not self.signed_in or self.expire_once:
            self.expire_once = False
            self.signed_in = False
            return FakeReply(200, b"<html>please sign in</html>")
        return FakeReply(200, self.file_bytes)


class ClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.site = FakeSeqta()
        self.client = api.SeqtaClient(self.site, "https://school.example", "parent", "right")

    async def test_signs_in_then_reads(self):
        self.assertEqual(await self.client.children(), [(11, "Sam Lee"), (12, "Kim Lee")])
        items, cycles = await self.client.timetable(11, date(2026, 12, 1), date(2026, 12, 9))
        self.assertEqual(items, [{"type": "class", "student": 11}])
        self.assertEqual(cycles, {"2026-12-02": ["Day C"]})
        self.assertEqual((await self.client.assignments(11))[0]["title"], "Essay")
        # One sign-in (two login calls) serves every later call.
        self.assertEqual([p for p, _ in self.site.calls].count("login"), 2)
        self.assertEqual(self.site.calls[3][1],
                         {"from": "2026-12-01", "until": "2026-12-09", "student": 11})

    async def test_expired_session_signs_in_again_once(self):
        await self.client.children()
        self.site.expire_once = True
        self.assertEqual(len(await self.client.children()), 2)
        self.assertEqual([p for p, _ in self.site.calls].count("login"), 4)
        # Each sign-in starts from an empty cookie jar.
        self.assertEqual(self.site.cookie_jar.cleared, 2)

    async def test_wrong_password(self):
        self.site.password = "changed"
        with self.assertRaises(api.SeqtaAuthError):
            await self.client.children()

    async def test_single_sign_on_only_school(self):
        self.site.basic = False
        with self.assertRaises(api.SeqtaPasswordLoginDisabled):
            await self.client.children()

    async def test_site_down_or_not_seqta(self):
        self.site.http_status = 503
        with self.assertRaises(api.SeqtaConnectionError):
            await self.client.children()
        self.site.http_status = 200
        self.site.raise_error = aiohttp.ClientConnectionError("no route")
        with self.assertRaises(api.SeqtaConnectionError):
            await self.client.children()

    async def test_http_401_is_an_auth_error(self):
        self.site.http_status = 401
        with self.assertRaises(api.SeqtaAuthError):
            await self.client.children()

    async def test_report_list_and_download(self):
        self.assertEqual((await self.client.reports(11))[0]["uuid"], "abc-123")
        self.assertEqual(await self.client.report_pdf("abc-123"), b"%PDF-1.7 pretend report")
        self.assertEqual(self.site.calls[-1],
                         ("load/file", {"type": "report", "file": "abc-123"}))

    async def test_download_signs_in_again_when_the_session_expired(self):
        await self.client.children()
        self.site.expire_once = True
        self.assertTrue((await self.client.report_pdf("abc-123")).startswith(b"%PDF-"))

    async def test_download_that_is_not_a_pdf_is_refused(self):
        self.site.file_bytes = b"<html>report not found</html>"
        with self.assertRaises(api.SeqtaError):
            await self.client.report_pdf("abc-123")

    async def test_assessment_calls_send_the_ids_seqta_needs(self):
        self.assertEqual((await self.client.subjects(11))[0]["name"], "Sam Lee")
        past = await self.client.past_assessments(11, 7, 70)
        self.assertEqual(past["feedback"][0], {"id": 5, "metaclassID": 70})
        self.assertEqual(self.site.calls[-1],
                         ("assessment/list/past", {"programme": 7, "metaclass": 70, "student": 11}))
        detail = await self.client.assessment(11, 5, 70)
        self.assertEqual(detail["engagement"]["feedbackComment"], "Well done")
        self.assertEqual(self.site.calls[-1],
                         ("assessment/get", {"assessment": 5, "student": 11, "metaclass": 70}))

    async def test_errors_never_carry_the_password(self):
        self.site.password = "changed"
        try:
            await self.client.children()
        except api.SeqtaError as err:
            self.assertNotIn("right", str(err))


class UrlTests(unittest.TestCase):
    def test_only_the_host_is_kept_and_https_forced(self):
        for text in ("engage.school.edu.au", "http://Engage.School.edu.au/",
                     " https://engage.school.edu.au/seqta/parent/#?page=/home "):
            self.assertEqual(api.normalise_url(text), "https://engage.school.edu.au")

    def test_nonsense_is_refused(self):
        for text in ("", "   ", "https://", "my school"):
            with self.assertRaises(ValueError, msg=text):
                api.normalise_url(text)


if __name__ == "__main__":
    unittest.main()
