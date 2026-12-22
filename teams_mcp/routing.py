"""Pure reply-routing logic. No I/O, so every rule is unit-testable.

Order (plan §8, locked):
1. The message replies to / quotes one of our logged asks -> that ask.
2. The message contains a [Q-XXXX] tag of an ask to this sender in this chat -> that ask.
3. Exactly one open ask to this sender in this chat (sent before the message) -> that ask.
4. More than one -> ambiguous (caller sends one clarification).
5. None -> unsolicited.

An ask sent to a group chat has no single recipient (recipient_id ""). Any member can answer
it, but only by rule 1 or 2; rules 3-4 skip it, because matching there would be a guess.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

TAG_RE = re.compile(r"\[(Q-[A-Z2-9]{4})\]")
_TAG_STRIP_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class Ask:
    ref: str
    chat_id: str
    message_id: str
    recipient_id: str
    created: str  # ISO-8601 UTC
    status: str  # open | answered | expired


@dataclass(frozen=True)
class Incoming:
    message_id: str
    chat_id: str
    sender_id: str
    created: str
    text: str
    quoted_ids: tuple[str, ...]


@dataclass(frozen=True)
class Route:
    kind: str  # quoted | tag | single | ambiguous | unsolicited | own
    ref: str | None = None
    candidates: tuple[str, ...] = ()


def text_from_html(body: str) -> str:
    """Strip markup from a Teams HTML body to plain text (never executed or echoed as HTML)."""
    no_quotes = re.sub(r"(?is)<attachment[^>]*>.*?</attachment>", " ", body or "")
    no_quotes = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", no_quotes)
    text = _TAG_STRIP_RE.sub(" ", no_quotes)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def route(msg: Incoming, asks: list[Ask], own_user_id: str) -> Route:
    if msg.sender_id == own_user_id:
        return Route("own")
    # Only asks in this chat, to this sender or the whole group, sent before this message.
    mine = [
        a for a in asks
        if a.chat_id == msg.chat_id and a.recipient_id in ("", msg.sender_id) and a.created <= msg.created
    ]
    by_msg = {a.message_id: a for a in mine}
    for qid in msg.quoted_ids:
        if qid in by_msg:
            return Route("quoted", by_msg[qid].ref)
    by_ref = {a.ref: a for a in mine}
    for tag in TAG_RE.findall(msg.text):
        if tag in by_ref:
            return Route("tag", tag)
    open_asks = [a for a in mine if a.status == "open" and a.recipient_id]
    if len(open_asks) == 1:
        return Route("single", open_asks[0].ref)
    if len(open_asks) > 1:
        return Route("ambiguous", None, tuple(a.ref for a in open_asks))
    return Route("unsolicited")
