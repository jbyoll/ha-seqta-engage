"""Small client for the SEQTA Engage (parent) web API.

SEQTA has no official parent API. These are the same JSON calls the Engage
web page makes: sign in, list the children, read a timetable, list upcoming
assessments. Nothing here writes to SEQTA.

Nothing in this file imports Home Assistant, so it can be unit-tested with a
fake session (see tests/test_api.py).
"""

from __future__ import annotations

from datetime import date
from typing import Any
from urllib.parse import urlsplit

import aiohttp

# Every Engage call is a POST under this path on the school's own site.
API_PATH = "/seqta/parent/"
TIMEOUT = aiohttp.ClientTimeout(total=30)
# Report PDFs are a few MB, so they get longer, and a size limit as a backstop.
FILE_TIMEOUT = aiohttp.ClientTimeout(total=120)
MAX_FILE_BYTES = 50 * 1024 * 1024


class SeqtaError(Exception):
    """Any problem talking to SEQTA."""


class SeqtaConnectionError(SeqtaError):
    """The site could not be reached or did not answer like SEQTA."""


class SeqtaAuthError(SeqtaError):
    """SEQTA refused the username and password."""


class SeqtaPasswordLoginDisabled(SeqtaError):
    """The school only allows single sign-on, which this client cannot do."""


def normalise_url(text: str) -> str:
    """'pconnect.school.edu.au/seqta/' -> 'https://pconnect.school.edu.au'.

    Only the host is kept and https is always used, because a password is
    sent. Raises ValueError when no host can be found.
    """
    text = text.strip()
    if "//" not in text:
        text = "https://" + text
    host = urlsplit(text).netloc
    if not host or " " in host:
        raise ValueError(text)
    return "https://" + host.lower()


class SeqtaClient:
    """One signed-in parent session.

    ``session`` must have its own cookie jar: SEQTA keeps the sign-in in a
    session cookie.
    """

    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        username: str,
        password: str,
    ) -> None:
        self._session = session
        self._base = base_url.rstrip("/") + API_PATH
        self._username = username
        self._password = password
        self._signed_in = False

    async def _raw(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """POST one call and return SEQTA's whole JSON reply."""
        try:
            async with self._session.post(
                self._base + path, json=body, timeout=TIMEOUT
            ) as resp:
                if resp.status in (401, 403):
                    raise SeqtaAuthError(f"{path}: HTTP {resp.status}")
                if resp.status >= 400:
                    raise SeqtaConnectionError(f"{path}: HTTP {resp.status}")
                # content_type=None: accept JSON whatever header SEQTA sends.
                reply = await resp.json(content_type=None)
        except (TimeoutError, aiohttp.ClientError) as err:
            raise SeqtaConnectionError(f"{path}: {type(err).__name__}") from err
        except ValueError as err:  # the reply was not JSON
            raise SeqtaConnectionError(f"{path}: not a SEQTA reply") from err
        if not isinstance(reply, dict):
            raise SeqtaConnectionError(f"{path}: not a SEQTA reply")
        return reply

    async def login(self) -> None:
        """Sign in with the parent username and password."""
        self._signed_in = False
        # Start clean, so an expired session cookie cannot confuse SEQTA.
        self._session.cookie_jar.clear()

        # An empty login call starts the session and says whether this school
        # accepts passwords ("basic"). The Engage page does the same.
        hello = await self._raw("login", {})
        if str(hello.get("status")) != "200":
            raise SeqtaConnectionError("this does not look like a SEQTA Engage site")
        if (hello.get("payload") or {}).get("basic") is not True:
            raise SeqtaPasswordLoginDisabled("password sign-in is turned off")

        # Same fields the SEQTA login page sends. Never log this body or the
        # reply: they can hold the password.
        reply = await self._raw(
            "login",
            {
                "username": self._username,
                "password": self._password,
                "mode": "normal",
                "query": None,
            },
        )
        payload = reply.get("payload")
        # A refused password comes back as a non-200 status, either on the
        # reply or inside its payload.
        inner = payload.get("status", "200") if isinstance(payload, dict) else "200"
        if str(reply.get("status")) != "200" or str(inner) != "200":
            raise SeqtaAuthError("SEQTA rejected the sign-in")
        self._signed_in = True

    async def _call(self, path: str, body: dict[str, Any]) -> Any:
        """Make one data call and return its payload, signing in as needed."""
        if not self._signed_in:
            await self.login()
        reply = await self._raw(path, body)
        if str(reply.get("status")) != "200":
            # Most likely the session expired: sign in again and retry once.
            await self.login()
            reply = await self._raw(path, body)
            if str(reply.get("status")) != "200":
                raise SeqtaError(f"{path} returned status {reply.get('status')}")
        return reply.get("payload")

    async def children(self) -> list[tuple[int, str]]:
        """Return [(student id, full name)] for this parent login."""
        payload = await self._call("load/timetable", {"list": True}) or []
        # Seen as a list; the open-source client also handles a dict.
        rows = payload.values() if isinstance(payload, dict) else payload
        return [(row["id"], str(row["name"]).strip()) for row in rows]

    async def timetable(
        self, child_id: int, first: date, last: date
    ) -> tuple[list[dict], dict]:
        """Return (timetable rows, {date: cycle day names}) for a date range."""
        payload = await self._call(
            "load/timetable",
            {"from": first.isoformat(), "until": last.isoformat(), "student": child_id},
        )
        # Fail loudly: a malformed reply must not look like "no school".
        if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
            raise SeqtaError("SEQTA sent an unexpected timetable")
        return payload["items"], payload.get("cycles") or {}

    async def assignments(self, child_id: int) -> list[dict]:
        """Return the child's upcoming assessments and assignments."""
        payload = await self._call("assessment/list/upcoming", {"student": child_id})
        if not isinstance(payload, list):
            raise SeqtaError("SEQTA sent an unexpected assessment list")
        return payload

    async def subjects(self, child_id: int) -> list[dict]:
        """Return the subject lists SEQTA holds, one group per student.

        Each group has the student's name and a list of terms; each term lists
        subjects with the "programme" and "metaclass" numbers the assessment
        calls need.
        """
        payload = await self._call("load/subjects", {"student": child_id})
        if not isinstance(payload, list):
            raise SeqtaError("SEQTA sent an unexpected subject list")
        return payload

    async def past_assessments(
        self, child_id: int, programme: int, metaclass: int
    ) -> dict:
        """Return one subject's past assessments (marked, pending, and so on)."""
        payload = await self._call(
            "assessment/list/past",
            {"programme": programme, "metaclass": metaclass, "student": child_id},
        )
        if not isinstance(payload, dict):
            raise SeqtaError("SEQTA sent an unexpected assessment list")
        return payload

    async def assessment(self, child_id: int, assessment_id: int, metaclass: int) -> dict:
        """Return one assessment in full, including the teacher's comment."""
        payload = await self._call(
            "assessment/get",
            {"assessment": assessment_id, "student": child_id, "metaclass": metaclass},
        )
        if not isinstance(payload, dict):
            raise SeqtaError("SEQTA sent an unexpected assessment")
        return payload

    async def reports(self, child_id: int) -> list[dict]:
        """Return the child's published school reports (details, not files)."""
        payload = await self._call("load/reports", {"student": child_id})
        if not isinstance(payload, list):
            raise SeqtaError("SEQTA sent an unexpected report list")
        return payload

    async def _file(self, uuid: str) -> bytes | None:
        """GET one report file. None means "not a PDF", usually signed out."""
        try:
            async with self._session.get(
                self._base + "load/file",
                params={"type": "report", "file": uuid},
                timeout=FILE_TIMEOUT,
            ) as resp:
                if resp.status in (401, 403):
                    return None
                if resp.status >= 400:
                    raise SeqtaConnectionError(f"load/file: HTTP {resp.status}")
                data = await resp.read()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise SeqtaConnectionError(f"load/file: {type(err).__name__}") from err
        if len(data) > MAX_FILE_BYTES:
            raise SeqtaError("that report is larger than 50 MB")
        # SEQTA redirects to the PDF. Anything else (a login page, an error
        # page) is not the report.
        return data if data[:5] == b"%PDF-" else None

    async def report_pdf(self, uuid: str) -> bytes:
        """Download one report as PDF bytes, signing in again if needed."""
        if not self._signed_in:
            await self.login()
        data = await self._file(uuid)
        if data is None:
            # Most likely the session expired: sign in again and retry once.
            await self.login()
            data = await self._file(uuid)
            if data is None:
                raise SeqtaError("SEQTA did not return a PDF for that report")
        return data
