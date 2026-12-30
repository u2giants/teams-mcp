"""Microsoft Graph access as claude@popcre.com (delegated, MSAL device code + refresh token)."""

from __future__ import annotations

import asyncio
import os
import threading
from urllib.parse import quote

import httpx
import msal

GRAPH = "https://graph.microsoft.com/v1.0"
SCOPES = [
    "Chat.Read",
    "ChatMessage.Send",
    "Chat.Create",
    "People.Read",
    "User.ReadBasic.All",
    "Files.Read",
    "Files.Read.All",
]


class NotSignedIn(RuntimeError):
    pass


class ImageTooLarge(ValueError):
    pass


class GraphClient:
    def __init__(self, tenant_id: str, client_id: str, cache_path: str, allowed_upn: str,
                 scopes: list[str] = SCOPES):
        self.scopes = scopes
        self.allowed_upn = allowed_upn.lower()
        self.cache_path = cache_path
        self._cache = msal.SerializableTokenCache()
        if os.path.exists(cache_path):
            with open(cache_path, encoding="utf-8") as f:
                self._cache.deserialize(f.read())
        self._app = msal.PublicClientApplication(
            client_id, authority=f"https://login.microsoftonline.com/{tenant_id}", token_cache=self._cache
        )
        self._lock = threading.Lock()
        self.login_state: dict = {"state": "idle"}
        self._http = httpx.AsyncClient(timeout=30)

    # ---- token handling -------------------------------------------------
    def _save(self) -> None:
        if self._cache.has_state_changed:
            tmp = self.cache_path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(self._cache.serialize())
            os.replace(tmp, self.cache_path)

    def account(self) -> dict | None:
        for acc in self._app.get_accounts():
            if acc.get("username", "").lower() == self.allowed_upn:
                return acc
        return None

    def token(self) -> str:
        with self._lock:
            acc = self.account()
            if not acc:
                raise NotSignedIn("Connector is not signed in as " + self.allowed_upn)
            res = self._app.acquire_token_silent(self.scopes, account=acc)
            self._save()
        if not res or "access_token" not in res:
            raise NotSignedIn("Refresh failed: " + str((res or {}).get("error_description", "no token")))
        return res["access_token"]

    def start_device_login(self) -> dict:
        flow = self._app.initiate_device_flow(scopes=self.scopes)
        if "user_code" not in flow:
            raise RuntimeError(flow.get("error_description", "device flow failed"))
        self.login_state = {"state": "pending", "message": flow["message"],
                            "user_code": flow["user_code"], "verification_uri": flow["verification_uri"]}

        def finish():
            res = self._app.acquire_token_by_device_flow(flow)
            upn = (res.get("id_token_claims") or {}).get("preferred_username", "").lower()
            with self._lock:
                if "access_token" in res and upn == self.allowed_upn:
                    self._save()
                    self.login_state = {"state": "signed_in", "upn": upn}
                    return
                # Wrong account or failure: drop anything cached for it.
                for acc in self._app.get_accounts():
                    if acc.get("username", "").lower() != self.allowed_upn:
                        self._app.remove_account(acc)
                self._save()
                self.login_state = {"state": "refused" if upn else "failed",
                                    "detail": upn or res.get("error_description", "")[:200]}

        threading.Thread(target=finish, daemon=True).start()
        return self.login_state

    # ---- Graph calls ------------------------------------------------------
    async def _req(self, method: str, path: str, **kw) -> dict:
        tok = await asyncio.to_thread(self.token)
        headers = {"Authorization": f"Bearer {tok}", **kw.pop("headers", {})}
        url = path if path.startswith("http") else GRAPH + path
        for attempt in range(3):
            r = await self._http.request(method, url, headers=headers, **kw)
            if r.status_code == 429 or r.status_code >= 500:
                await asyncio.sleep(min(int(r.headers.get("Retry-After", "2")), 10) * (attempt + 1))
                continue
            break
        if r.status_code >= 400:
            raise RuntimeError(f"Graph {method} {path.split('?')[0]} -> {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else {}

    async def me(self) -> dict:
        return await self._req("GET", "/me?$select=id,displayName,userPrincipalName")

    async def search_people(self, query: str, top: int = 10) -> list[dict]:
        q = query.replace('"', "")
        res = await self._req(
            "GET",
            f'/users?$search="displayName:{q}" OR "mail:{q}"&$select=id,displayName,mail,jobTitle&$top={top}',
            headers={"ConsistencyLevel": "eventual"},
        )
        return res.get("value", [])

    async def list_chats(self, top: int = 30) -> list[dict]:
        res = await self._req("GET", f"/me/chats?$expand=members&$top={top}&$orderby=lastMessagePreview/createdDateTime desc")
        return res.get("value", [])

    @staticmethod
    def _members(user_ids) -> list[dict]:
        bind = "https://graph.microsoft.com/v1.0/users('{}')"
        return [{"@odata.type": "#microsoft.graph.aadUserConversationMember", "roles": ["owner"],
                 "user@odata.bind": bind.format(uid)} for uid in user_ids]

    async def create_one_on_one(self, my_id: str, user_id: str) -> dict:
        return await self._req("POST", "/chats", json={
            "chatType": "oneOnOne", "members": self._members((my_id, user_id))})

    async def create_group(self, user_ids: list[str], topic: str) -> dict:
        return await self._req("POST", "/chats", json={
            "chatType": "group", "topic": topic, "members": self._members(user_ids)})

    async def send(self, chat_id: str, html_body: str, mentions: list[dict] | None = None) -> dict:
        payload: dict = {"body": {"contentType": "html", "content": html_body}}
        if mentions:
            payload["mentions"] = mentions
        return await self._req("POST", f"/chats/{chat_id}/messages", json=payload)

    async def messages(self, chat_id: str, top: int = 20) -> list[dict]:
        res = await self._req("GET", f"/chats/{chat_id}/messages?$top={top}&$orderby=createdDateTime desc")
        return res.get("value", [])

    @staticmethod
    def message_path(chat_id: str, message_id: str) -> str:
        return f"/chats/{quote(chat_id, safe='')}/messages/{quote(message_id, safe='')}"

    async def message(self, chat_id: str, message_id: str) -> dict:
        return await self._req("GET", self.message_path(chat_id, message_id))

    async def image_bytes(self, path: str, max_bytes: int) -> tuple[bytes, str]:
        """Download Graph content with a hard limit on the bytes retained."""
        token = await asyncio.to_thread(self.token)
        async with self._http.stream("GET", GRAPH + path, headers={"Authorization": f"Bearer {token}"}) as response:
            if response.status_code != 302 or not path.startswith("/shares/"):
                return await self._read_image(response, max_bytes)
            # Graph's file download URL is preauthenticated.
            download_url = httpx.URL(response.headers["location"])
            if download_url.scheme != "https" or not download_url.host:
                raise ValueError("invalid file download URL")
        async with self._http.stream("GET", download_url) as response:
            return await self._read_image(response, max_bytes)

    @staticmethod
    async def _read_image(response: httpx.Response, max_bytes: int) -> tuple[bytes, str]:
        response.raise_for_status()
        length = response.headers.get("content-length", "")
        if length.isdecimal() and int(length) > max_bytes:
            raise ImageTooLarge()
        data = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
            if len(data) + len(chunk) > max_bytes:
                raise ImageTooLarge()
            data.extend(chunk)
        return bytes(data), response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
