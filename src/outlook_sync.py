"""Outlook course mail via delegated, read-only Microsoft Graph access."""
from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit
from uuid import UUID

import keyring
import requests

from mail_sync import MailSyncError

GRAPH = "https://graph.microsoft.com/v1.0"
SCOPE = "https://graph.microsoft.com/Mail.Read offline_access"
SERVICE = "tum-study-helper-outlook"


def _tenant(value):
    if value in {"common", "organizations", "consumers"}:
        return value
    try:
        return str(UUID(value))
    except (ValueError, TypeError):
        raise MailSyncError("Outlook 租户须为 common、organizations、consumers 或租户 ID。") from None


def _oauth(session, tenant, action, fields):
    base = f"https://login.microsoftonline.com/{_tenant(tenant)}/oauth2/v2.0"
    response = session.post(f"{base}/{action}", data=fields, timeout=20, allow_redirects=False)
    try:
        result = response.json()
    except ValueError:
        raise MailSyncError(f"Microsoft 授权请求未成功（HTTP {response.status_code}）。") from None
    if not isinstance(result, dict) or (response.status_code != 200 and not result.get("error")):
        raise MailSyncError(f"Microsoft 授权请求未成功（HTTP {response.status_code}）。")
    return result


def authorize(client_id, tenant, folder):
    try:
        client_id = str(UUID(client_id))
    except ValueError:
        raise MailSyncError("请输入 Microsoft Entra 应用的客户端 ID。") from None
    tenant = _tenant(tenant)
    folder = folder.strip()
    if not folder or len(folder) > 128:
        raise MailSyncError("请输入有效的 Outlook 文件夹名称。")
    with requests.Session() as session:
        device = _oauth(session, tenant, "devicecode", {"client_id": client_id, "scope": SCOPE})
        if device.get("error"):
            raise MailSyncError("Microsoft 未能启动授权，请检查应用的账户类型和公共客户端设置。")
        uri = urlsplit(device["verification_uri"])
        if (uri.scheme, uri.netloc, uri.path) != ("https", "www.microsoft.com", "/devicelogin"):
            if (uri.scheme, uri.netloc, uri.path) != ("https", "microsoft.com", "/devicelogin"):
                raise MailSyncError("Microsoft 授权地址无效。")
        if uri.query or uri.fragment:
            raise MailSyncError("Microsoft 授权地址无效。")
        print(f"请在浏览器打开 {uri.geturl()} 并输入 {device['user_code']}。", flush=True)
        expires = time.monotonic() + int(device["expires_in"])
        interval = max(1, int(device["interval"]))
        while time.monotonic() + interval < expires:
            time.sleep(interval)
            result = _oauth(session, tenant, "token", {
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "client_id": client_id, "device_code": device["device_code"],
            })
            error = result.get("error")
            if error == "authorization_pending":
                continue
            if error == "slow_down":
                interval += 5
                continue
            if error or not result.get("refresh_token"):
                raise MailSyncError("Outlook 授权未完成。学校账号可能需要管理员同意。")
            config = {"client_id": client_id, "tenant": tenant, "folder": folder,
                      "refresh_token": result["refresh_token"]}
            client = Outlook(config, session=session)
            client.set_access(result)
            client.find_folder()
            client.save_config()
            return {"ok": True, "folder": folder}
    raise MailSyncError("Outlook 授权已超时。")


class Outlook:
    provider = "outlook"

    def __init__(self, credentials, session=None):
        self.credentials = credentials
        self.session = session or requests.Session()
        self.access = None
        self.expires = 0
        self._account_key = None
        self.message_ids = {}

    @classmethod
    def configured(cls):
        value = keyring.get_password(SERVICE, "oauth")
        if not value:
            raise MailSyncError("尚未连接 Outlook，请先运行 outlook-setup。")
        return cls(json.loads(value))

    def save_config(self):
        keyring.set_password(SERVICE, "oauth", json.dumps(self.credentials))

    def set_access(self, result):
        scopes = {scope.rsplit("/", 1)[-1].casefold() for scope in result.get("scope", "").split()}
        if "mail.read" not in scopes or "mail.readwrite" in scopes:
            raise MailSyncError("未取得 Outlook Mail.Read 只读权限。")
        self.access = result["access_token"]
        self.expires = time.monotonic() + max(1, int(result.get("expires_in", 3600)) - 60)

    def _get(self, url, **params):
        endpoint = urlsplit(url)
        if (endpoint.scheme, endpoint.netloc) != ("https", "graph.microsoft.com") or endpoint.fragment:
            raise MailSyncError("Microsoft Graph 返回了无效的地址。")
        if time.monotonic() >= self.expires:
            result = _oauth(self.session, self.credentials["tenant"], "token", {
                "grant_type": "refresh_token", "client_id": self.credentials["client_id"],
                "refresh_token": self.credentials["refresh_token"], "scope": SCOPE,
            })
            if result.get("error"):
                raise MailSyncError("Outlook 授权已失效，请重新运行 outlook-setup。")
            self.set_access(result)
            refreshed = result.get("refresh_token")
            if refreshed and refreshed != self.credentials["refresh_token"]:
                self.credentials["refresh_token"] = refreshed
                self.save_config()
        response = self.session.get(url, params=params, timeout=20, allow_redirects=False, headers={
            "Authorization": f"Bearer {self.access}",
            "Prefer": 'IdType="ImmutableId", outlook.body-content-type="text"',
        })
        if response.status_code != 200:
            if response.status_code == 401:
                self.expires = 0
            raise MailSyncError(f"Outlook 读取失败（HTTP {response.status_code}）。")
        value = response.json()
        if not isinstance(value, dict):
            raise MailSyncError("Outlook 响应格式无效。")
        return value

    def _pages(self, url, **params):
        seen = set()
        while url:
            if url in seen:
                raise MailSyncError("Outlook 分页未前进。")
            seen.add(url)
            page = self._get(url, **params)
            yield from page["value"]
            url = page.get("@odata.nextLink")
            params = {}

    @property
    def account_key(self):
        if self._account_key is None:
            inbox = self._get(GRAPH + "/me/mailFolders/inbox", **{"$select": "id"})
            self._account_key = hashlib.sha256(inbox["id"].encode()).hexdigest()[:20]
        return self._account_key

    def find_folder(self):
        matches = [row["id"] for row in self._pages(GRAPH + "/me/mailFolders", **{"$select": "id,displayName"})
                   if row["displayName"].casefold() == self.credentials["folder"].casefold()]
        if len(matches) != 1:
            raise MailSyncError("找不到唯一的 Outlook 邮件文件夹。请在邮箱顶层创建对应文件夹。")
        return matches[0]

    def ids(self, since):
        self.message_ids.clear()
        folder_id = quote(self.find_folder(), safe="")
        cutoff = since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for row in self._pages(f"{GRAPH}/me/mailFolders/{folder_id}/messages", **{
            "$select": "id", "$filter": f"receivedDateTime ge {cutoff}", "$top": 100,
        }):
            message_id = hashlib.sha256(row["id"].encode()).hexdigest()[:32]
            self.message_ids[message_id] = row["id"]
            yield message_id

    def message(self, message_id):
        raw_id = quote(self.message_ids[message_id], safe="")
        value = self._get(f"{GRAPH}/me/messages/{raw_id}", **{
            "$select": "subject,uniqueBody,sentDateTime,receivedDateTime,webLink",
        })
        date = value.get("sentDateTime") or value["receivedDateTime"]
        published = datetime.fromisoformat(date.replace("Z", "+00:00"))
        body = value.get("uniqueBody") or {}
        plain = body.get("content") or "" if body.get("contentType", "").casefold() == "text" else ""
        return value.get("subject") or "", plain, published, value["webLink"]
