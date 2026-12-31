"""Teams MCP connector: Claude sessions talk to coworkers on Teams as claude@popcre.com.

See plan_teams-mcp.md for the design. Routes:
  /mcp                 Streamable HTTP MCP (bearer)
  /healthz             public liveness
  /wait/{ref}          long-poll for a reply (per-ask X-Wait-Key, no bearer)
  /admin/login/start   start device-code sign-in (bearer)
  /admin/login/status  sign-in state (bearer)
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import html
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass

import uvicorn
from fastmcp import FastMCP
from fastmcp.tools import ToolResult
from mcp.types import ImageContent, TextContent
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from teams_mcp import value_request
from teams_mcp.graph import GraphClient, NotSignedIn
from teams_mcp.images import add_message_images
from teams_mcp.routing import Ask, Incoming, route, text_from_html
from teams_mcp.routing import Route as RouteResult
from teams_mcp.store import Store, now_iso
from teams_mcp.waiting import make_pass, wake_command

log = logging.getLogger("teams-mcp")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
# File downloads can include a preauthenticated URL in HTTPX's request logs.
logging.getLogger("httpx").setLevel(logging.WARNING)

# Albert Hazan: every group chat with a coworker includes him (owner rule 2026-12-22).
ALBERT_USER_ID = "6930f20e-6e91-43a3-909a-1fe21e03d4ce"
POLL_SECONDS = 15
MAX_WAIT = 50
FACT_SECONDS = 90  # longest read of ColdLion and DesignFlow for one value request
STALE_SECONDS = 120  # no good Teams read for this long = not listening


@dataclass
class Config:
    bearer: str
    tenant_id: str
    client_id: str
    allowed_upn: str
    own_user_id: str
    data_dir: str
    public_url: str
    test_mode: bool
    backup_url: str = ""
    backup_secret: str = ""

    @classmethod
    def from_env(cls) -> "Config":
        e = os.environ.get
        return cls(
            bearer=e("MCP_BEARER_TOKEN", ""),
            tenant_id=e("TENANT_ID", "1caeb1c0-a087-4cb9-b046-a5e22404f971"),
            client_id=e("CLIENT_ID", "4d200dd5-f0ee-44d8-bd9c-faf4b8305acb"),
            allowed_upn=e("ALLOWED_UPN", "claude@popcre.com"),
            own_user_id=e("OWN_USER_ID", "dd219b13-9a78-467b-bc17-5ca847764975"),
            data_dir=e("DATA_DIR", "/data"),
            public_url=e("PUBLIC_URL", "https://teams-mcp.designflow.app").rstrip("/"),
            test_mode=e("MCP_TEST_MODE", "") == "1",
            backup_url=e("BACKUP_URL", "").rstrip("/"),
            backup_secret=e("BACKUP_WAIT_SECRET", ""),
        )


class BearerAuth(BaseHTTPMiddleware):
    def __init__(self, app, token: str):
        super().__init__(app)
        self.token = token

    async def dispatch(self, request: Request, call_next):
        p = request.url.path
        if p == "/healthz" or p.startswith("/wait/"):
            return await call_next(request)
        auth = request.headers.get("authorization", "")
        given = auth[7:] if auth.startswith("Bearer ") else ""
        if not self.token or not hmac.compare_digest(given.encode(), self.token.encode()):
            return JSONResponse({"error": "unauthorized"}, status_code=401,
                                headers={"WWW-Authenticate": 'Bearer realm="teams-mcp"'})
        return await call_next(request)


# A host, an optional numeric port, then a path. An address with user details (https://a@b) never matches.
_HTTPS_RE = re.compile(r"""(?<![\w/:])https://[A-Za-z0-9.-]+(?::\d+)?(?![\w.:@-])(?:[/?#][^\s<>"'`\\]*)?""")


def html_from_text(text: str) -> str:
    """Escape everything; plain https addresses become links that show their own full address."""
    out, pos = [], 0
    for match in _HTTPS_RE.finditer(text):
        url = match.group().rstrip(".,;:!?")
        if url.endswith(")") and "(" not in url:
            url = url.rstrip(").,;:!?")
        esc = html.escape(url)
        out += [html.escape(text[pos:match.start()]), f'<a href="{esc}">{esc}</a>']
        pos = match.start() + len(url)
    out.append(html.escape(text[pos:]))
    return "".join(out).replace(chr(10), "<br>")


def add_mentions(body: str, members: list[dict]) -> tuple[str, list[dict]]:
    """Turn "@Full Name" of a chat member into a real Teams mention. body is already escaped."""
    ids = {html.escape(m["displayName"]).lower(): m for m in members if m.get("displayName") and m.get("userId")}
    if not ids:
        return body, []
    names = "|".join(re.escape(n) for n in sorted(ids, key=len, reverse=True))
    mentions: list[dict] = []

    def tag(match: re.Match) -> str:
        if match.group(1) is None:  # a link: leave it alone
            return match.group()
        member = ids[match.group(1).lower()]
        n = len(mentions)
        mentions.append({"id": n, "mentionText": member["displayName"], "mentioned": {"user": {
            "id": member["userId"], "displayName": member["displayName"], "userIdentityType": "aadUser"}}})
        return f'<at id="{n}">{html.escape(member["displayName"])}</at>'

    return re.sub(rf"<a .*?</a>|(?<!\w)@({names})(?!\w)", tag, body, flags=re.IGNORECASE), mentions


def to_incoming(m: dict, chat_id: str) -> Incoming:
    sender = ((m.get("from") or {}).get("user") or {})
    quoted = tuple(a.get("id", "") for a in (m.get("attachments") or []) if a.get("contentType") == "messageReference")
    return Incoming(
        message_id=m["id"], chat_id=chat_id, sender_id=sender.get("id", ""),
        created=m.get("createdDateTime", ""), text=text_from_html((m.get("body") or {}).get("content", "")),
        quoted_ids=quoted,
    )


class Connector:
    def __init__(self, cfg: Config, graph: GraphClient | None = None, store: Store | None = None):
        self.cfg = cfg
        os.makedirs(cfg.data_dir, exist_ok=True)
        self.store = store or Store(os.path.join(cfg.data_dir, "teams.db"))
        self.graph = graph or GraphClient(cfg.tenant_id, cfg.client_id,
                                          os.path.join(cfg.data_dir, "msal_cache.json"), cfg.allowed_upn)
        self.last_poll: dict = {}
        self.facts = value_request.facts
        self._value_request = asyncio.Lock()
        self._last_good_poll: float | None = None

    # ---- polling and routing ------------------------------------------------
    async def poll_once(self) -> None:
        self.store.expire_old()
        for chat_id in self.store.open_chat_ids():
            msgs = await self.graph.messages(chat_id)
            for m in sorted(msgs, key=lambda x: x.get("createdDateTime", "")):
                if m.get("messageType") != "message" or self.store.seen(m["id"]):
                    continue
                inc = to_incoming(m, chat_id)
                r = route(inc, self.store.asks_for_chat(chat_id), self.cfg.own_user_id)
                name = (((m.get("from") or {}).get("user") or {}).get("displayName"))
                self.store.record_message(inc, name, r)
                log.info("routed message chat=%s kind=%s ref=%s", chat_id[-8:], r.kind, r.ref)
                if r.kind == "ambiguous":
                    await self._clarify(chat_id, r.candidates)
        self.last_poll = {"at": now_iso(), "ok": True}
        self._last_good_poll = time.monotonic()

    def listening(self) -> bool:
        """True while Teams is really being read, not merely while this process is up."""
        return self._last_good_poll is not None and time.monotonic() - self._last_good_poll < STALE_SECONDS

    async def _clarify(self, chat_id: str, refs: tuple[str, ...]) -> None:
        lines = []
        for ref in refs:
            a = self.store.get_ask(ref)
            snippet = html.escape(a["text"][:80] + ("…" if len(a["text"]) > 80 else ""))
            lines.append(f"<li>[{ref}] {snippet}</li>")
        body = ("<p>I have more than one open question for you, so I'm not sure which one that answers. "
                "Please reply to the question you mean (or include its tag):</p><ul>" + "".join(lines) + "</ul>")
        sent = await self.graph.send(chat_id, body)
        # Our own clarification is never routed.
        self.store.record_message(Incoming(sent.get("id", f"clar-{time.time()}"), chat_id, self.cfg.own_user_id,
                                           sent.get("createdDateTime", now_iso()), "clarification", ()),
                                  "Claude", RouteResult("own"))

    async def poll_forever(self) -> None:
        while True:
            try:
                await self.poll_once()
            except NotSignedIn as e:
                self.last_poll = {"at": now_iso(), "ok": False, "error": str(e)}
            except Exception as e:  # keep polling; surface the error in account_status
                log.exception("poll failed")
                self.last_poll = {"at": now_iso(), "ok": False, "error": str(e)[:300]}
            await asyncio.sleep(POLL_SECONDS)

    async def wait(self, ref: str, timeout: float) -> dict:
        deadline = time.monotonic() + max(0.0, min(timeout, MAX_WAIT))
        while True:
            replies = self.store.replies(ref)
            if replies:
                return {"status": "answered", "ref": ref, "replies": replies}
            if time.monotonic() >= deadline:
                ask = self.store.get_ask(ref)
                return {"status": "waiting" if ask["status"] == "open" else ask["status"], "ref": ref,
                        "listening": self.listening()}
            await asyncio.sleep(2)

    async def send(self, text: str, asker: str, user_id: str | None = None, chat_id: str | None = None,
                   expect_reply: bool = True) -> dict:
        if not (user_id or chat_id):
            raise ValueError("give user_id or chat_id")
        if user_id and not chat_id:
            chat_id = (await self.graph.create_one_on_one(self.cfg.own_user_id, user_id))["id"]
        esc = html_from_text(text)
        members: list[dict] = []
        if "@" in text or not user_id:
            members = next((c.get("members", []) for c in await self.graph.list_chats(50) if c["id"] == chat_id), [])
        esc, mentions = add_mentions(esc, members)
        extra = {"mentions": mentions} if mentions else {}
        if not expect_reply:
            sent = await self.graph.send(chat_id, f"<p>{esc}</p>", **extra)
            # Notification only: recorded as our own message, no ask is opened.
            self.store.record_message(to_incoming(sent, chat_id), "Claude", RouteResult("own"))
            return {"ref": None, "chat_id": chat_id, "expect_reply": False,
                    "note": "notification only; no ask opened"}
        recipient_id, recipient_name = user_id, None
        if not recipient_id:
            others = [m for m in members if m.get("userId") != self.cfg.own_user_id]
            if len(others) == 1:
                recipient_id, recipient_name = others[0].get("userId"), others[0].get("displayName")
        ref = self.store.new_ref()
        sent = await self.graph.send(chat_id, f"<p>[{ref}] {esc}</p>", **extra)
        key = self.store.add_ask(ref, asker, chat_id, sent["id"], recipient_id or "", recipient_name, text,
                                 sent.get("createdDateTime", now_iso()))
        # Our own outgoing message is never routed.
        self.store.record_message(to_incoming(sent, chat_id), "Claude", RouteResult("own"))
        return {"ref": ref, "chat_id": chat_id, "expect_reply": True, "wait_key": key,
                "wake_command": self.wake_command(ref, key)}

    async def send_value_request(self, text: str, asker: str, chat_id: str, dry_run: bool = False) -> dict:
        """Check a request for new merchandise values and, only when nothing stops it, send that same text."""
        async with self._value_request:  # one at a time, so a repeated call sees the first one's ask
            chat = next((c for c in await self.graph.list_chats(50) if c["id"] == chat_id), None)
            stops, notes = value_request.form_stops(text, chat), []
            if not stops:
                rows, _ = value_request.read(text)
                for ask in self.store.list_asks(limit=500):
                    if ask["status"] == "open" and any(
                            row in rows for row in value_request.read(ask["text"])[0]):
                        stops.append(f"one of these values is already asked for in {ask['ref']}")
                try:
                    live, places = await asyncio.wait_for(
                        asyncio.to_thread(self.facts, {row["mg_type"] for row in rows}), FACT_SECONDS)
                    wrong, notes = value_request.problems(rows, live, places)
                    stops += wrong
                except Exception as error:  # nothing unread may pass, and no address or key is shown
                    log.warning("value request facts failed: %s", type(error).__name__)
                    stops.append(f"ColdLion or DesignFlow could not be read ({type(error).__name__}), so nothing was checked")
            log.info("value request chat=%s stops=%d dry_run=%s", chat_id[-8:], len(stops), dry_run)
            if stops or dry_run:
                return {"sent": False, "clean": not stops, "stops": stops, "notes": notes}
            return {"sent": True, "clean": True, "stops": [], "notes": notes, **await self.send(text, asker, chat_id=chat_id)}

    async def create_group(self, user_ids: list[str], topic: str) -> dict:
        topic = topic.strip()
        try:
            wanted = {str(uuid.UUID(u)) for u in user_ids}
        except ValueError:
            raise ValueError("user_ids must be ids from search_people") from None
        others = wanted - {self.cfg.own_user_id, ALBERT_USER_ID}
        if not topic or not others:
            raise ValueError("a group needs a topic and at least one coworker")
        members = {self.cfg.own_user_id, ALBERT_USER_ID} | others
        for c in await self.graph.list_chats(top=50):
            if (c.get("chatType") == "group" and c.get("topic") == topic
                    and {m.get("userId") for m in c.get("members", [])} == members):
                return {"chat_id": c["id"], "created": False}
        c = await self.graph.create_group(sorted(members), topic)
        return {"chat_id": c["id"], "created": True}

    def close_ask(self, ref: str) -> dict:
        status = self.store.close_ask(ref)
        if status is None:
            raise ValueError("unknown ref")
        return {"ref": ref, "status": status}

    def wake_command(self, ref: str, key: str) -> str:
        url = f"{self.cfg.public_url}/wait/{ref}?timeout={MAX_WAIT}"
        if not (self.cfg.backup_url and self.cfg.backup_secret):
            return wake_command(ref, key, url)
        a = self.store.get_ask(ref)
        ask = Ask(ref, a["chat_id"], a["message_id"], a["recipient_id"], a["created"], a["status"])
        return wake_command(ref, key, url, f"{self.cfg.backup_url}/wait?timeout={MAX_WAIT}",
                            make_pass(self.cfg.backup_secret, ask))


def build_mcp(conn: Connector) -> FastMCP:
    mcp = FastMCP(
        "teams",
        instructions=(
            "Microsoft Teams as the dedicated account claude@popcre.com (display name \"Albert's Claude\"). "
            "Never message a coworker privately (owner rule 2026-12-22). Ask only in the shared group chat "
            "that includes that person, Albert Hazan and Albert's Claude, titled \"<Name>+Claude+Albert\" "
            "(for example \"Carlos+Claude+Albert\"): list_chats -> find the group by its topic and members "
            "-> send_message with its chat_id (pass your session name as asker). If no such group exists, "
            "create it with create_group_chat, but only when Albert has asked for that group; create_chat "
            "makes only a private chat. Only Albert himself may be messaged one to one. This rule gives no permission to send. "
            "send_message returns a [Q-XXXX] ref and a wake_command: run wake_command with the Bash tool "
            "in the background (run_in_background) so you are woken when the person replies, however long that "
            "takes (up to 7 days); exit code 2 means nothing was listening: run it again; or call "
            "wait_for_reply for a short in-turn wait. Replies are routed to the asking session by Teams "
            "reply/quote, tag, or single open question; ambiguous replies trigger a clarification to the person. "
            "In a group chat only a Teams reply/quote or the typed tag is routed, so ask for one of those."
        ),
    )

    @mcp.tool
    async def account_status() -> dict:
        """Who the connector is signed in as, and the last reply-poll result."""
        acc = conn.graph.account()
        return {"signed_in_as": acc.get("username") if acc else None,
                "login": conn.graph.login_state, "last_poll": conn.last_poll}

    @mcp.tool
    async def search_people(query: str) -> list[dict]:
        """Find coworkers by name or email. Returns id, displayName, mail, jobTitle."""
        return await conn.graph.search_people(query)

    @mcp.tool
    async def list_chats() -> list[dict]:
        """Recent chats of claude@popcre.com with their members and topic. Use it to find the shared
        group chat ("<Name>+Claude+Albert") to ask a coworker in."""
        out = []
        for c in await conn.graph.list_chats():
            out.append({"chat_id": c["id"], "type": c.get("chatType"), "topic": c.get("topic"),
                        "members": [m.get("displayName") for m in c.get("members", [])]})
        return out

    @mcp.tool
    async def create_chat(user_id: str) -> dict:
        """Create (or reuse) the private 1:1 chat between claude@popcre.com and the given user id.
        For Albert only: coworkers are messaged only in a shared group chat that includes Albert."""
        c = await conn.graph.create_one_on_one(conn.cfg.own_user_id, user_id)
        return {"chat_id": c["id"]}

    @mcp.tool
    async def create_group_chat(user_ids: list[str], topic: str) -> dict:
        """Create (or reuse) a shared group chat, only when Albert has asked for it. user_ids: the
        coworkers' ids from search_people. Albert and Albert's Claude are always included. topic: the
        group name, for example "Carlos+Claude+Albert". Sends no message; use send_message with chat_id."""
        return await conn.create_group(user_ids, topic)

    @mcp.tool
    async def send_message(text: str, asker: str, user_id: str | None = None, chat_id: str | None = None,
                           expect_reply: bool = True) -> dict:
        """Send a message as claude@popcre.com. To reach a coworker pass chat_id of the shared group chat
        that includes them, Albert and Albert's Claude ("<Name>+Claude+Albert", found with list_chats).
        user_id sends a private 1:1 message: use it only for Albert himself, never for a coworker.
        asker = your session name, recorded in the ask log.
        To tag someone so Teams notifies them, write @ and their full display name as list_chats shows it,
        for example "@Carlos Corral"; it works only for members of that chat.
        expect_reply=true (default): opens an ask; the message is prefixed with a [Q-XXXX] tag and the
        result has ref, wait_key and wake_command (run it in the background to be woken by the reply).
        expect_reply=false: notification only; no ask, no tag, no ref, so a later reply is never routed to it."""
        return await conn.send(text, asker, user_id, chat_id, expect_reply)

    @mcp.tool
    async def send_value_request(text: str, asker: str, chat_id: str, dry_run: bool = False) -> dict:
        """The only way to ask Carlos to request new MG02 or MG03 values. Hand in the whole message; this server
        checks it against live ColdLion, DesignFlow's parents and POP's rules, then sends exactly that text or
        refuses it and says why. chat_id: the shared group "Carlos+Claude+Albert".
        Write each value on a line of its own, exactly like this, with the codes and names DesignFlow shows:
        Please request Cork as a new MG03 under J Object > F4 Figural (EH001, Tabletop).
        (MG02: "... as a new MG02 under J Object (EH001, Tabletop).") The other lines may only explain why.
        dry_run=true checks and sends nothing. When sent, the result has ref and wake_command, as send_message does.
        If it is refused, correct the facts or stop; never send the request another way."""
        return await conn.send_value_request(text, asker, chat_id, dry_run)

    @mcp.tool
    async def close_ask(ref: str) -> dict:
        """Close an open ask by its ref (e.g. Q-ABCD) so later replies are no longer routed to it.
        Answered or expired asks are left unchanged; the current status is returned."""
        return conn.close_ask(ref)

    @mcp.tool(output_schema={
        "type": "object",
        "properties": {"result": {"type": "array", "items": {"type": "object", "additionalProperties": True}}},
        "required": ["result"],
        "x-fastmcp-wrap-result": True,
    })
    async def read_messages(chat_id: str, limit: int = 20) -> ToolResult:
        """Latest chat messages (newest first) with text, quoted message ids and images."""
        out = []
        images: list[ImageContent] = []
        for m in await conn.graph.messages(chat_id, min(max(limit, 1), 50)):
            if m.get("messageType") != "message":
                continue
            inc = to_incoming(m, chat_id)
            row = {"message_id": inc.message_id, "from": ((m.get("from") or {}).get("user") or {}).get("displayName"),
                   "created": inc.created, "text": inc.text, "quotes": list(inc.quoted_ids)}
            await add_message_images(conn.graph, chat_id, m, row, images)
            out.append(row)
        return ToolResult(
            content=[TextContent(type="text", text=json.dumps(out, ensure_ascii=False)), *images],
            structured_content={"result": out},
            meta={"fastmcp": {"wrap_result": True}},
        )

    @mcp.tool(output_schema={"type": "object", "additionalProperties": True})
    async def get_replies(ref: str) -> ToolResult:
        """Replies routed to one ask, with its status and any reply images."""
        ask = conn.store.get_ask(ref)
        if not ask:
            raise ValueError("unknown ref")
        chat_id = ask["chat_id"]  # A reply is routed only to an ask in its own chat.
        replies = conn.store.replies(ref)
        images: list[ImageContent] = []
        for reply in replies:
            message_id = reply["message_id"]
            reply["image_count"] = 0
            if not chat_id or not message_id:
                continue
            try:
                message = await conn.graph.message(chat_id, message_id)
            except Exception as error:
                log.warning("Teams reply image lookup failed for message %s: %s", message_id, type(error).__name__)
                continue
            await add_message_images(conn.graph, chat_id, message, reply, images)
        out = {"ref": ref, "status": ask["status"], "asker": ask["asker"], "replies": replies}
        return ToolResult(
            content=[TextContent(type="text", text=json.dumps(out, ensure_ascii=False)), *images],
            structured_content=out,
        )

    @mcp.tool
    async def wait_for_reply(ref: str, timeout_seconds: int = 45) -> dict:
        """Block up to 50 s for a reply to ref. For longer waits run the wake_command in the background."""
        if not conn.store.get_ask(ref):
            raise ValueError("unknown ref")
        return await conn.wait(ref, timeout_seconds)

    @mcp.tool
    async def list_asks(asker: str | None = None) -> list[dict]:
        """The ask log: which session asked whom what, and status."""
        return conn.store.list_asks(asker)

    return mcp


def create_app(cfg: Config | None = None, conn: Connector | None = None, start_poller: bool = True) -> Starlette:
    cfg = cfg or Config.from_env()
    if not cfg.bearer and not cfg.test_mode:
        raise RuntimeError("MCP_BEARER_TOKEN is required")
    conn = conn or Connector(cfg)
    mcp_app = build_mcp(conn).http_app(stateless_http=True, transport="http", path="/mcp")

    async def healthz(_: Request):
        return JSONResponse({"ok": True})

    async def wait_route(request: Request):
        ref = request.path_params["ref"]
        ask = conn.store.get_ask(ref)
        given = request.headers.get("x-wait-key", "")
        if not ask or not hmac.compare_digest(given.encode(), ask["wait_key"].encode()):
            return JSONResponse({"error": "not found"}, status_code=404)
        try:
            timeout = float(request.query_params.get("timeout", MAX_WAIT))
        except ValueError:
            timeout = MAX_WAIT
        return JSONResponse(await conn.wait(ref, timeout))

    async def login_start(_: Request):
        return JSONResponse(await asyncio.to_thread(conn.graph.start_device_login))

    async def login_status(_: Request):
        acc = conn.graph.account()
        return JSONResponse({"login": conn.graph.login_state, "signed_in_as": acc.get("username") if acc else None})

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with mcp_app.lifespan(app):
            task = asyncio.create_task(conn.poll_forever()) if start_poller else None
            try:
                yield
            finally:
                if task:
                    task.cancel()

    return Starlette(
        routes=[
            Route("/healthz", healthz),
            Route("/wait/{ref}", wait_route),
            Route("/admin/login/start", login_start, methods=["POST"]),
            Route("/admin/login/status", login_status),
            Mount("/", app=mcp_app),
        ],
        middleware=[Middleware(BearerAuth, token=cfg.bearer)],
        lifespan=lifespan,
    )


if __name__ == "__main__":
    uvicorn.run(create_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8765")), log_level="info")
