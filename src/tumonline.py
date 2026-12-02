"""Read-only TUMonline (https://campus.tum.de/tumonline) via its official token API.

This is the ``wbservicesbasic`` interface the TUM Campus App uses (checked live
2026-11-28; endpoint names and XML fields from github.com/TUM-Dev/campus-flutter).
No password and no browser session: a token is requested once
(``wbservicesbasic.requestToken``, TUMonline then e-mails the user), the user
activates it in TUMonline (Token-Management) and ticks which functions it may use.
The caller reads the token from the system keyring in ``tum_moodle_auto.py``
and passes it as ``pToken``. This module never touches the keyring.

Requests only go to campus.tum.de, only to the read endpoints below, never follow
redirects, and never create or delete anything (terminCreate/terminDelete and the
other side-effect endpoints are not allowed). Dates are TUMonline's own strings,
Europe/Berlin local time ("YYYY-MM-DD HH:MM:SS").
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from urllib.parse import quote, urlencode, urlsplit

import requests

TUMONLINE_HOST = "campus.tum.de"
API_BASE = f"https://{TUMONLINE_HOST}/tumonline/"
API_PREFIX = "/tumonline/wbservicesbasic."
READ_ENDPOINTS = frozenset({"isTokenConfirmed", "kalender", "veranstaltungenEigene", "noten"})
TOKEN_REQUEST = "requestToken"
TOKEN_NAME = "TUM Study Helper"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
TIMEOUT = 30
MIN_SECRET_LENGTH = 8
TOKEN_PATTERN = re.compile(r"[0-9A-Za-z]{16,64}")
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
SETUP_HINT = "Run python -I tum_moodle_auto.py setup-tumonline."


class TumOnlineError(Exception):
    """A TUMonline failure whose message is safe to show (never contains the token)."""


class NoToken(TumOnlineError):
    pass


class TokenNotConfirmed(TumOnlineError):
    pass


class NoPermission(TumOnlineError):
    pass


def validated_url(url: str, endpoints=READ_ENDPOINTS) -> str:
    """Only https://campus.tum.de/tumonline/wbservicesbasic.<allowed endpoint>."""
    parts = urlsplit(url)
    endpoint = parts.path[len(API_PREFIX):] if parts.path.startswith(API_PREFIX) else ""
    if (parts.scheme != "https" or parts.hostname != TUMONLINE_HOST or parts.port not in (None, 443)
            or parts.username or parts.password or parts.fragment or endpoint not in endpoints):
        raise TumOnlineError("The URL is outside the permitted read-only TUMonline endpoints.")
    return url


class TumOnlineSession(requests.Session):
    """Check every prepared request; redirects are never followed."""

    def __init__(self):
        super().__init__()
        self.allowed_endpoints = READ_ENDPOINTS
        self.headers["User-Agent"] = "Mozilla/5.0 (compatible; tum-study-helper)"
        self.max_redirects = 0

    def send(self, request, **kwargs):
        validated_url(request.url, self.allowed_endpoints)
        kwargs["allow_redirects"] = False
        return super().send(request, **kwargs)


# ---------------------------------------------------------------- XML parsing

def _text(element) -> str | None:
    if element is None:
        return None
    value = "".join(element.itertext()).strip()
    return value or None


def parse_xml(text: str):
    """Parse a TUMonline answer; raise a safe error for its <error> documents."""
    if re.search(r"<!(?:DOCTYPE|ENTITY)", text, re.IGNORECASE):
        raise TumOnlineError("The TUMonline response could not be parsed safely.")
    try:
        root = ET.fromstring(text.encode("utf-8") if isinstance(text, str) else text)
    except ET.ParseError:
        raise TumOnlineError("TUMonline returned an unexpected response format.") from None
    if root.tag == "error":
        raise error_from_message(_text(root.find("message")) or "")
    return root


def error_from_message(message: str) -> TumOnlineError:
    message = message.strip()
    if "nicht bestätigt" in message:
        return TokenNotConfirmed(
            "TUMonline 令牌还没激活：登录 TUMonline → 右上角头像 → 「令牌管理」（Token-Management），"
            f"把「{TOKEN_NAME}」设为已激活，再勾选需要的权限。")
    if "ungültig" in message:
        return NoToken(f"TUMonline 令牌无效（可能已被删除）。{SETUP_HINT} --new 重新申请。")
    if "Keine Rechte" in message or "nicht erlaubt" in message:
        return NoPermission(
            f"TUMonline 令牌没有这项权限：在 TUMonline「令牌管理」里给「{TOKEN_NAME}」勾选对应功能"
            "（日历 / 我的课程 / 成绩）。")
    shown = re.sub(r"[0-9A-Za-z]{16,64}", "***", message)[:200]
    return TumOnlineError(f"TUMonline 报错：{shown or '未说明原因'}")


def _rows(root, tag: str) -> list:
    return [child for child in root if child.tag == tag]


def parse_confirmed(root) -> bool:
    node = root if root.tag == "confirmed" else root.find("confirmed")
    value = (_text(node) or "").lower()
    if value not in ("true", "false"):
        raise TumOnlineError("TUMonline returned an unrecognized token status.")
    return value == "true"


def parse_token(root) -> str:
    node = root if root.tag == "token" else root.find("token")
    token = _text(node) or ""
    if not TOKEN_PATTERN.fullmatch(token):
        raise TumOnlineError("TUMonline did not return a usable token.")
    return token


def _lv_number(url: str | None) -> str | None:
    match = re.search(r"(?:^|[?&])(?:cLvNr|pLvNr|pLVNr|LvNr)=(\d+)", urlsplit(url or "").query)
    return match.group(1) if match else None


def _safe_link(url: str | None) -> str | None:
    """Keep only plain https links on campus.tum.de (calendar entries point to the course page)."""
    if not url:
        return None
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != TUMONLINE_HOST or parts.username or parts.password:
        return None
    if "ptoken" in parts.query.lower():
        return None
    return url


MODULE_CODE = re.compile(r"\(([A-Z]{2,8}\d{3,6})\)")


def parse_calendar(root) -> list[dict]:
    """<events><event><nr/><status/><url/><title/><description/><dtstart/><dtend/><location/>…

    Live descriptions read "<fix|verschoben|…>; <Abhaltung|Prüfungstermin|…>; <note>"
    (2026-11-28); titles carry the module code, e.g. "Diskrete Strukturen (INHN0004) VO".
    """
    events = []
    for event in _rows(root, "event"):
        status = _text(event.find("status"))
        url = _safe_link(_text(event.find("url")))
        title = _text(event.find("title"))
        description = _text(event.find("description"))
        parts = [p.strip() for p in (description or "").split(";")]
        kind = parts[1] if len(parts) > 1 and parts[1] else None
        code = MODULE_CODE.search(title or "")
        events.append({
            "id": _text(event.find("nr")),
            "title": title,
            "module_code": code.group(1) if code else None,
            "appointment_type": kind,
            "exam": bool(kind and "prüfung" in kind.lower()),
            "description": description,
            "start": _text(event.find("dtstart")),
            "end": _text(event.find("dtend")),
            "locations": [t for t in (_text(n) for n in event.findall("location")) if t],
            "status": status,
            "cancelled": bool(status and "CANCEL" in status.upper()),
            "course_number": _lv_number(url),
            "url": url,
        })
    events.sort(key=lambda e: (e["start"] or "", e["title"] or ""))
    return events


LECTURE_FIELDS = {
    "id": "stp_sp_nr", "course_number": "stp_lv_nr", "title": "stp_sp_titel",
    "duration": "dauer_info", "hours_per_week": "stp_sp_sst", "type": "stp_lv_art_name",
    "type_short": "stp_lv_art_kurz", "semester": "semester_name", "semester_id": "semester_id",
    "organisation": "org_name_betreut", "lecturers": "vortragende_mitwirkende",
}

GRADE_FIELDS = {
    "date": "datum", "course_number": "lv_nummer", "semester": "lv_semester", "title": "lv_titel",
    "examiner": "pruefer_nachname", "grade": "uninotenamekurz", "exam_type": "exam_typ_name",
    "mode": "modus", "credits": "lv_credits", "study": "studienbezeichnung",
    "degree": "abschluss_name_kurz",
}


def _fields(row, mapping: dict) -> dict:
    return {key: _text(row.find(tag)) for key, tag in mapping.items()}


def parse_lectures(root) -> list[dict]:
    """<rowset><row>… for veranstaltungenEigene; personal identifiers are left out."""
    lectures = [_fields(row, LECTURE_FIELDS) for row in _rows(root, "row")]
    lectures.sort(key=lambda r: (r["semester_id"] or "", r["title"] or ""), reverse=False)
    return lectures


def parse_grades(root) -> list[dict]:
    """<rowset><row>… for noten. Grades stay TUMonline's strings ("1,7", "B" = bestanden)."""
    grades = [_fields(row, GRADE_FIELDS) for row in _rows(root, "row")]
    grades.sort(key=lambda r: (r["date"] or "", r["title"] or ""), reverse=True)
    return grades


def in_window(events: list[dict], days_before: int, days_after: int, search: str = "",
              now: datetime | None = None) -> list[dict]:
    now = now or datetime.now()
    first = (now - timedelta(days=days_before)).strftime(DATE_FORMAT)
    last = (now + timedelta(days=days_after)).strftime(DATE_FORMAT)
    needle = search.strip().lower()
    kept = []
    for event in events:
        start, end = event["start"] or "", event["end"] or event["start"] or ""
        if not start or end < first or start > last:
            continue
        if needle and needle not in " ".join(
                str(event.get(k) or "") for k in ("title", "description", "course_number",
                                                  "module_code")).lower():
            continue
        kept.append(event)
    return kept


# ---------------------------------------------------------------- client

class TumOnline:
    """Lazy client: nothing is read or sent until a method is called."""

    def __init__(self, get_token, get_username=None):
        self._get_token = get_token
        self._get_username = get_username
        self._token = None
        self.session = TumOnlineSession()

    def secrets(self) -> set[str]:
        token = self._token
        return {token, quote(token, safe="")} if isinstance(token, str) and len(token) >= MIN_SECRET_LENGTH else set()

    def _token_value(self) -> str:
        if self._token is None:
            token = self._get_token()
            if not token:
                raise NoToken(f"TUMonline needs a token. {SETUP_HINT}")
            self._token = token
        return self._token

    def _get(self, endpoint: str, params: dict | None = None, token: bool = True):
        query = dict(params or {})
        if token:
            query["pToken"] = self._token_value()
        url = f"{API_BASE}wbservicesbasic.{endpoint}?{urlencode(query)}"
        try:
            response = self.session.get(url, timeout=TIMEOUT, stream=True)
        except requests.RequestException as exc:
            raise TumOnlineError(f"Could not connect to TUMonline ({type(exc).__name__}).") from None
        try:
            if response.is_redirect or 300 <= response.status_code < 400:
                raise TumOnlineError("TUMonline redirected the request. The connection was stopped.")
            if response.status_code != 200:
                raise TumOnlineError(f"TUMonline returned HTTP {response.status_code}.")
            chunks, size = [], 0
            for chunk in response.iter_content(65536):
                size += len(chunk)
                if size > MAX_RESPONSE_BYTES:
                    raise TumOnlineError("The TUMonline response exceeded the size limit.")
                chunks.append(chunk)
        finally:
            response.close()
        return parse_xml(b"".join(chunks).decode(response.encoding or "utf-8", errors="replace"))

    def request_token(self, username: str, name: str = TOKEN_NAME) -> str:
        """Side effect: TUMonline creates an inactive token and e-mails the user. Setup only."""
        if not re.fullmatch(r"[a-z]{2}\d{2}[a-z]{3}", username or ""):
            raise TumOnlineError("The saved TUM ID has the wrong format. Use a value such as ab12cde.")
        previous = self.session.allowed_endpoints
        self.session.allowed_endpoints = frozenset({TOKEN_REQUEST})
        try:
            root = self._get(TOKEN_REQUEST, {"pUsername": username, "pTokenName": name}, token=False)
        finally:
            self.session.allowed_endpoints = previous
        self._token = parse_token(root)
        return self._token

    def token_confirmed(self) -> bool:
        return parse_confirmed(self._get("isTokenConfirmed"))

    def calendar(self, days_before: int = 7, days_after: int = 120, search: str = "") -> dict:
        days_before = max(0, min(int(days_before), 400))
        days_after = max(0, min(int(days_after), 400))
        events = parse_calendar(self._get("kalender"))
        kept = in_window(events, days_before, days_after, search)
        return {"events": kept, "count": len(kept), "total_in_feed": len(events),
                "timezone": "Europe/Berlin", "days_before": days_before, "days_after": days_after}

    def courses(self) -> list[dict]:
        return parse_lectures(self._get("veranstaltungenEigene"))

    def grades(self) -> list[dict]:
        return parse_grades(self._get("noten"))
