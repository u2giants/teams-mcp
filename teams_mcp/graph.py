"""Microsoft Graph access as claude@popcre.com (delegated, MSAL device code + refresh token)."""

from __future__ import annotations

import asyncio
import os
import threading

import httpx
import msal

GRAPH = "https://graph.microsoft.com/v1.0"
SCOPES = ["Chat.Read", "ChatMessage.Send", "Chat.Create", "People.Read", "User.ReadBasic.All"]


class NotSignedIn(RuntimeError):
    pass


class GraphClient:
    def __init__(self, tenant_id: str, client_id: str, cache_path: str, allowed_upn: str):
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
            res = self._app.acquire_token_silent(SCOPES, account=acc)
            self._save()
        if not res or "access_token" not in res:
            raise NotSignedIn("Refresh failed: " + str((res or {}).get("error_description", "no token")))
        return res["access_token"]

    def start_device_login(self) -> dict:
        flow = self._app.initiate_device_flow(scopes=SCOPES)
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

    async def create_one_on_one(self, my_id: str, user_id: str) -> dict:
        bind = "https://graph.microsoft.com/v1.0/users('{}')"
        body = {
            "chatType": "oneOnOne",
            "members": [
                {"@odata.type": "#microsoft.graph.aadUserConversationMember", "roles": ["owner"],
                 "user@odata.bind": bind.format(uid)}
                for uid in (my_id, user_id)
            ],
        }
        return await self._req("POST", "/chats", json=body)

    async def send(self, chat_id: str, html_body: str) -> dict:
        return await self._req("POST", f"/chats/{chat_id}/messages",
                               json={"body": {"contentType": "html", "content": html_body}})

    async def messages(self, chat_id: str, top: int = 20) -> list[dict]:
        res = await self._req("GET", f"/chats/{chat_id}/messages?$top={top}&$orderby=createdDateTime desc")
        return res.get("value", [])
