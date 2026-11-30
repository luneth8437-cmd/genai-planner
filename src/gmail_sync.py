"""Opt-in Gmail collection using the read-only API and an explicit Gmail label."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time
import webbrowser
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import keyring
import requests

from task_normalization import normalize_time, text_key

API = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
SERVICE = "tum-study-helper-gmail"
MESSAGE_ID = re.compile(r"[a-f0-9]{16,32}")
LABEL = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{0,63}")
TASK = re.compile(r"\b(assignment|exercise|problem set|homework|hausaufgabe|übungsblatt|quiz|exam|klausur)\s*"
                  r"(?:#\s*)?([0-9]{1,4})\b", re.I)
DUE = re.compile(r"\b(?:deadline(?:\s+(?:has\s+been\s+)?extended\s+to|\s+is\s+now)?|"
                 r"due(?:\s+(?:date\s+is|on|by|at))?|submit\s+by|abgabefrist|verlängert\s+bis)"
                 r"(?:\s*[:=]\s*|\s+)(.+)", re.I)
KINDS = {"quiz": "quiz", "exam": "exam", "klausur": "exam"}
LOOKBACK = timedelta(days=14)


class GmailError(ValueError):
    pass


def _json(request, *args, **kwargs):
    response = request(*args, timeout=20, allow_redirects=False, **kwargs)
    if response.status_code != 200:
        raise GmailError(f"Gmail 请求未成功（HTTP {response.status_code}）。")
    result = response.json()
    if not isinstance(result, dict):
        raise GmailError("Gmail 响应格式无效。")
    return result


def authorize(client_file, label):
    """Obtain consent for the user's Desktop OAuth client, storing credentials in keyring."""
    if not LABEL.fullmatch(label):
        raise GmailError("Gmail 标签只能使用字母、数字、下划线和连字符，且以字母开头。")
    client = json.loads(Path(client_file).read_text(encoding="utf-8-sig"))["installed"]
    client_id, client_secret = client["client_id"], client["client_secret"]
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    received = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # The callback path contains the authorization code.

        def do_GET(self):
            path = urlsplit(self.path)
            query = parse_qs(path.query)
            valid = path.path == "/" and query.get("state") == [state] and len(query.get("code", [])) == 1
            if valid:
                received["code"] = query["code"][0]
            elif path.path == "/" and query.get("state") == [state] and "error" in query:
                received["denied"] = True
            self.send_response(200 if valid else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write((b"Authorization received. Return to Planner." if valid
                              else b"Authorization not completed. Return to Planner."))

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        redirect = f"http://127.0.0.1:{server.server_port}/"
        params = dict(client_id=client_id, redirect_uri=redirect, response_type="code",
                      scope=SCOPE, access_type="offline", prompt="consent", state=state,
                      code_challenge=challenge, code_challenge_method="S256")
        if not webbrowser.open(AUTHORIZE + "?" + urlencode(params)):
            raise GmailError("无法打开 Google 授权浏览器。")
        expires = time.monotonic() + 180
        while not received and time.monotonic() < expires:
            server.timeout = min(1, max(0, expires - time.monotonic()))
            server.handle_request()
    if "code" not in received:
        raise GmailError("未收到 Gmail 授权。")
    result = _json(requests.post, TOKEN_ENDPOINT, data=dict(
        client_id=client_id, client_secret=client_secret, code=received["code"],
        code_verifier=verifier, redirect_uri=redirect, grant_type="authorization_code"))
    if SCOPE not in result.get("scope", "").split() or not result.get("refresh_token"):
        raise GmailError("未获得 Gmail 只读授权和后台刷新权限。")
    keyring.set_password(SERVICE, "oauth", json.dumps(dict(
        client_id=client_id, client_secret=client_secret,
        refresh_token=result["refresh_token"], label=label)))
    return {"ok": True, "label": label}


class Gmail:
    def __init__(self, credentials, session=None):
        self.credentials = credentials
        self.session = session or requests.Session()
        self.access = None
        self.expires = 0
        self._account_key = None
        self.label = credentials["label"]
        if not LABEL.fullmatch(self.label):
            raise GmailError("Gmail 标签配置无效。")

    @property
    def account_key(self):
        if self._account_key is None:
            profile = self._get("https://gmail.googleapis.com/gmail/v1/users/me/profile", fields="emailAddress")
            email = profile["emailAddress"].strip().casefold()
            self._account_key = hashlib.sha256(email.encode()).hexdigest()[:20]
        return self._account_key

    @classmethod
    def configured(cls):
        value = keyring.get_password(SERVICE, "oauth")
        if not value:
            raise GmailError("尚未连接 Gmail，请先运行 gmail-setup。")
        return cls(json.loads(value))

    def _get(self, endpoint, **params):
        if time.monotonic() >= self.expires:
            result = _json(self.session.post, TOKEN_ENDPOINT, data={
                key: self.credentials[key] for key in ("client_id", "client_secret", "refresh_token")
            } | {"grant_type": "refresh_token"})
            self.access = result["access_token"]
            self.expires = time.monotonic() + max(1, int(result.get("expires_in", 3600)) - 60)
        try:
            return _json(self.session.get, endpoint, params=params,
                         headers={"Authorization": "Bearer " + self.access})
        except GmailError:
            self.expires = 0
            raise

    def ids(self, since):
        page = None
        pages = set()
        while True:
            params = {"q": f"label:{self.label} after:{int(since.timestamp())}", "maxResults": 100}
            if page:
                params["pageToken"] = page
            result = self._get(API, **params)
            for item in result.get("messages", []):
                message_id = item["id"]
                if not MESSAGE_ID.fullmatch(message_id):
                    raise GmailError("Gmail 消息编号无效。")
                yield message_id
            page = result.get("nextPageToken")
            if not page:
                return
            if page in pages:
                raise GmailError("Gmail 分页未前进。")
            pages.add(page)

    def message(self, message_id):
        result = self._get(f"{API}/{message_id}", format="full", fields="internalDate,threadId,payload")
        payload = result["payload"]
        headers = {header.get("name", "").casefold(): header["value"] for header in payload.get("headers", [])}
        publication = datetime.fromtimestamp(int(result["internalDate"]) / 1000, timezone.utc)
        try:
            sent = parsedate_to_datetime(headers.get("date", ""))
            if sent.tzinfo is not None and sent <= publication + timedelta(minutes=5):
                publication = sent
        except (ValueError, TypeError, OverflowError):
            pass
        thread_id = result["threadId"]
        if not MESSAGE_ID.fullmatch(thread_id):
            raise GmailError("Gmail 会话编号无效。")
        return headers.get("subject", ""), plain_body(payload), publication, thread_id


def plain_body(part):
    """Read inline text only. Attached messages, HTML and attachment IDs stay unused."""
    if part.get("filename"):
        return ""
    mime = part.get("mimeType", "")
    if mime == "text/plain":
        data = part.get("body", {}).get("data", "")[:40000]
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")
    if mime.startswith("multipart/"):
        for child in part.get("parts", []):
            value = plain_body(child)
            if value:
                return value
    return ""


def course_names(entries):
    names = {}
    for entry in entries:
        if entry.completed:
            continue
        key = entry.folder.split()[0]
        for label in (key, entry.title, re.sub(r"\s*\([^()]+\)\s*$", "", entry.title)):
            name = text_key(label)
            if name:
                names.setdefault(name, set()).add(key)
    return names


def extract(subject, payload, publication, message_id, names, berlin_now, *, thread_id=None):
    """Accept one numbered task with one explicit and parseable deadline."""
    subject = subject[:400]
    payload = payload[:10000]
    lines = []
    for line in payload.splitlines():
        if re.match(r"^\s*(?:>|[- ]*(?:Forwarded message|Original Message)|On .+wrote:|Am .+schrieb)", line, re.I):
            break
        if line.strip():
            lines.append(line.strip())
    task = TASK.search(subject)
    if not task or len(list(TASK.finditer(subject))) != 1:
        return None
    subject_key = " " + text_key(subject) + " "
    matched = set().union(*(keys for name, keys in names.items() if f" {name} " in subject_key))
    if len(matched) != 1:
        return None
    reference = berlin_now(publication).date()
    deadlines = {}
    for line in [subject, *lines]:
        match = DUE.search(line)
        if match:
            raw = match[1].strip().rstrip(".!")
            parsed = normalize_time(raw, reference=reference)
            if parsed["precision"] or parsed["issue"] == "ambiguous_date":
                identity = parsed["at"] or parsed["date"] or raw
                deadlines[identity] = (raw, parsed)
    if len(deadlines) != 1:
        return None
    raw, parsed = next(iter(deadlines.values()))
    label, task_number = task.groups()
    kind = KINDS.get(label.casefold(), "assignment")
    course, = matched
    return {"title": f"{kind.title()} {int(task_number)}", "course_key": course, "kind": kind,
            "url": f"https://mail.google.com/mail/#all/{thread_id or message_id}", "source_id": message_id,
            "published_at": publication.isoformat(), "raw_due": raw,
            "due_at": parsed["at"] if not parsed["issue"] else None}


def collect(root, client, entries, *, now=None):
    """Look back for late label application, fetch unseen messages, and ingest locally."""
    import planner
    import study_check
    from local_lock import directory_lock

    now = now or datetime.now(timezone.utc)
    since = now - LOOKBACK
    path = Path(root) / "邮件同步记录.json"
    try:
        source = f"gmail:watch-{client.account_key}"
    except (GmailError, requests.RequestException, KeyError, TypeError, ValueError):
        return {"ok": False, "source": "gmail", "error": "无法读取 Gmail 账户，请检查授权或网络。"}
    with directory_lock(path):
        state = planner._read_json(path, "邮件同步记录")
        if state is None:
            state = {}
        if not isinstance(state, dict):
            raise GmailError("邮件同步记录损坏。")
        previous = state.get(source, {})
        if not isinstance(previous, dict):
            raise GmailError("邮件同步记录损坏。")
        cutoff = study_check.stamp(since)
        if any(not MESSAGE_ID.fullmatch(key) or not isinstance(value, str)
               for key, value in previous.items()):
            raise GmailError("邮件同步记录损坏。")
        seen = {key: value for key, value in previous.items() if value >= cutoff}
        before = set(seen)
        items = []
        skipped = 0
        names = course_names(entries)
        try:
            for message_id in client.ids(since):
                if message_id in seen:
                    continue
                subject, body, published, thread_id = client.message(message_id)
                item = extract(subject, body, published, message_id, names, planner.berlin_now, thread_id=thread_id)
                if item:
                    try:
                        item = study_check.normalize(item, source)
                    except (ValueError, planner.PlanError):
                        item = None
                if item:
                    items.append(item)
                else:
                    skipped += 1
                seen[message_id] = study_check.stamp(now)
        except (GmailError, requests.RequestException, KeyError, TypeError, ValueError):
            study_check.update(root, [{"source": source, "ok": False,
                                       "error": "Gmail 读取未完成，请检查网络或 Gmail 授权。"}], now=now)
            return {"ok": False, "source": "gmail", "checked": len(seen) - len(before)}
        study_check.update(root, [{"source": source, "ok": True, "items": items}], now=now)
        state[source] = seen
        planner._write_json(path, state)
    return {"ok": True, "source": "gmail", "imported": len(items), "skipped": skipped}
