"""Backup listener: answers a session's wait while the main service is down.

It can only read. It has no MCP tools, sends nothing, and signs in with Chat.Read alone.
A reply counts only when it quotes the question or carries its tag; an untagged reply is left
for the main service, which picks it up when it returns.

  python backup.py         serve /healthz and /wait
  python backup.py login   sign in as claude@ (prints the code a person enters)
"""

from __future__ import annotations

import asyncio
import os
import sys
import time

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from server import MAX_WAIT, POLL_SECONDS, Config, to_incoming
from teams_mcp.graph import GraphClient
from teams_mcp.routing import route
from teams_mcp.waiting import is_expired, read_pass

SCOPES = ["Chat.Read"]


class Reader:
    """Reads each chat at most once per POLL_SECONDS, however many sessions wait on it."""

    def __init__(self, graph):
        self.graph = graph
        self._cache: dict[str, tuple[float, list[dict]]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def messages(self, chat_id: str) -> list[dict]:
        async with self._locks.setdefault(chat_id, asyncio.Lock()):
            at, msgs = self._cache.get(chat_id, (float("-inf"), []))
            if time.monotonic() - at >= POLL_SECONDS:
                msgs = await self.graph.messages(chat_id, 50)
                self._cache[chat_id] = (time.monotonic(), msgs)
            return msgs


def replies_in(msgs: list[dict], ask, own_user_id: str) -> list[dict]:
    out = []
    for m in sorted(msgs, key=lambda x: x.get("createdDateTime", "")):
        if m.get("messageType") != "message":
            continue
        inc = to_incoming(m, ask.chat_id)
        kind = route(inc, [ask], own_user_id).kind
        if kind in ("quoted", "tag"):
            name = ((m.get("from") or {}).get("user") or {}).get("displayName")
            out.append({"message_id": inc.message_id, "sender_name": name, "created": inc.created,
                        "text": inc.text, "route": kind})
    return out


def create_backup_app(cfg: Config, graph) -> Starlette:
    if not cfg.backup_secret:
        raise RuntimeError("BACKUP_WAIT_SECRET is required")
    reader = Reader(graph)

    async def healthz(_: Request):
        return JSONResponse({"ok": True, "signed_in": bool(graph.account())})

    async def wait(request: Request):
        ask = read_pass(cfg.backup_secret, request.headers.get("x-wait-pass", ""))
        if not ask:
            return JSONResponse({"error": "not found"}, status_code=404)
        if is_expired(ask):
            return JSONResponse({"status": "expired", "ref": ask.ref})
        try:
            timeout = min(float(request.query_params.get("timeout", MAX_WAIT)), MAX_WAIT)
        except ValueError:
            timeout = MAX_WAIT
        deadline = time.monotonic() + timeout
        while True:
            try:
                replies = replies_in(await reader.messages(ask.chat_id), ask, cfg.own_user_id)
            except Exception as e:  # not signed in, or Teams unreachable: say so, never pretend to listen
                return JSONResponse({"status": "waiting", "ref": ask.ref, "listening": False,
                                     "error": type(e).__name__}, status_code=503)
            if replies:
                return JSONResponse({"status": "answered", "ref": ask.ref, "via": "backup", "replies": replies})
            if time.monotonic() >= deadline:
                return JSONResponse({"status": "waiting", "ref": ask.ref, "listening": True})
            await asyncio.sleep(2)

    return Starlette(routes=[Route("/healthz", healthz), Route("/wait", wait)])


def main() -> None:
    cfg = Config.from_env()
    os.makedirs(cfg.data_dir, exist_ok=True)
    graph = GraphClient(cfg.tenant_id, cfg.client_id, os.path.join(cfg.data_dir, "msal_cache.json"),
                        cfg.allowed_upn, SCOPES)
    if sys.argv[1:] == ["login"]:
        print(graph.start_device_login()["message"], flush=True)
        while graph.login_state["state"] == "pending":
            time.sleep(1)
        print(graph.login_state["state"])
        sys.exit(graph.login_state["state"] != "signed_in")
    uvicorn.run(create_backup_app(cfg, graph), host="127.0.0.1", port=int(os.environ.get("PORT", "8766")),
                log_level="warning")


if __name__ == "__main__":
    main()
