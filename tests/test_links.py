import asyncio

import pytest

from server import Config, Connector, html_from_text
from teams_mcp.routing import text_from_html


def test_https_address_becomes_a_link():
    assert html_from_text("See https://a.example/p/1.jpg\nok") == (
        'See <a href="https://a.example/p/1.jpg">https://a.example/p/1.jpg</a><br>ok')


def test_query_is_escaped_and_punctuation_left_out():
    assert html_from_text("(https://a.example/?x=1&y=2).") == (
        '(<a href="https://a.example/?x=1&amp;y=2">https://a.example/?x=1&amp;y=2</a>).')


@pytest.mark.parametrize("text", [
    "javascript:alert(1)", "javascript:https://a.example/", "http://a.example/", "data:text/html,x",
    "file:///c:/x", "https://", "https://good.example@evil.example/", "https://good.example:443@evil.example/",
    "https://u:p@evil.example/", "<a href='javascript:alert(1)'>x</a>",
])
def test_other_addresses_are_not_linked(text):
    assert "<" not in html_from_text(text)


@pytest.mark.parametrize("text", [
    'https://a.example/"onmouseover="alert(1)', "https://a.example/'><script>alert(1)</script>",
    "https://a.example/<img src=x onerror=alert(1)>", "https://a.example/`x`",
])
def test_hostile_address_cannot_leave_the_link(text):
    out = html_from_text(text)
    assert out.startswith('<a href="https://a.example/">https://a.example/</a>')
    assert out.count("<") == 2 and out.count('"') == 2


def test_group_ask_is_answered_by_a_quote_after_a_restart(tmp_path):
    class Graph:
        def __init__(self):
            self.msgs, self.sent = [], []

        async def list_chats(self, top=50):
            return [{"id": "g", "members": [{"userId": "me"}, {"userId": "pat"}, {"userId": "sam"}]}]

        async def send(self, chat_id, body):
            self.sent.append(body)
            return {"id": f"own-{len(self.sent)}", "createdDateTime": "2099-01-01T00:00:00Z"}

        async def messages(self, chat_id, top=20):
            return list(self.msgs)

    def reply(mid, attachments):
        return {"id": mid, "messageType": "message", "createdDateTime": "2099-01-02T00:00:00Z",
                "from": {"user": {"id": "pat"}}, "body": {"content": "<p>yes</p>"}, "attachments": attachments}

    cfg, g = Config("x", "t", "c", "claude@popcre.com", "me", str(tmp_path), "https://x", False), Graph()
    out = asyncio.run(Connector(cfg, graph=g).send("https://a.example/1.jpg ok?", "s", chat_id="g"))
    assert text_from_html(g.sent[0]) == f"[{out['ref']}] https://a.example/1.jpg ok?"

    after = Connector(cfg, graph=g)  # a new process on the same database
    g.msgs = [reply("r1", [])]
    asyncio.run(after.poll_once())
    assert after.store.get_ask(out["ref"])["status"] == "open" and len(g.sent) == 1
    g.msgs.append(reply("r2", [{"contentType": "messageReference", "id": "own-1"}]))
    asyncio.run(after.poll_once())
    waited = asyncio.run(after.wait(out["ref"], 0))
    assert waited["status"] == "answered" and [r["message_id"] for r in waited["replies"]] == ["r2"]
    assert out["wake_command"] == after.wake_command(out["ref"], after.store.get_ask(out["ref"])["wait_key"])
