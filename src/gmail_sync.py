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

from mail_sync import MESSAGE_ID, MailSyncError

API = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
SERVICE = "tum-study-helper-gmail"
LABEL = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{0,63}")


class GmailError(MailSyncError):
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
    provider = "gmail"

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
        url = f"https://mail.google.com/mail/#all/{thread_id}"
        return headers.get("subject", ""), plain_body(payload), publication, url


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
