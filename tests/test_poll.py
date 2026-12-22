import asyncio
from server import Config, Connector


class FakeGraph:
    def __init__(self):
        self.sent = []
        self.msgs = []

    async def messages(self, chat_id, top=20):
        return list(self.msgs)

    async def send(self, chat_id, body):
        self.sent.append(body)
        return {"id": f"own-{len(self.sent)}", "createdDateTime": "2099-01-03T00:00:00Z"}


def m(mid, sender, text, created, quoted=None):
    return {"id": mid, "messageType": "message", "createdDateTime": created,
            "from": {"user": {"id": sender, "displayName": sender}},
            "body": {"content": f"<p>{text}</p>"},
            "attachments": [{"contentType": "messageReference", "id": quoted}] if quoted else []}


def test_poll_routes_and_clarifies(tmp_path):
    cfg = Config("x", "t", "c", "claude@popcre.com", "me", str(tmp_path), "https://x", False)
    g = FakeGraph()
    conn = Connector(cfg, graph=g)
    conn.store.add_ask("Q-AAAA", "s1", "c1", "a1", "pat", "Pat", "one?", "2099-01-01T00:00:00Z")
    conn.store.add_ask("Q-BBBB", "s2", "c1", "b1", "pat", "Pat", "two?", "2099-01-01T00:00:01Z")
    g.msgs = [m("r1", "pat", "yes", "2099-01-02T00:00:00Z")]
    asyncio.run(conn.poll_once())
    assert len(g.sent) == 1 and "Q-AAAA" in g.sent[0] and "Q-BBBB" in g.sent[0]
    assert conn.store.replies("Q-AAAA") == [] and conn.store.replies("Q-BBBB") == []
    g.msgs.append(m("r2", "pat", "it was two: yes", "2099-01-02T00:01:00Z", quoted="b1"))
    asyncio.run(conn.poll_once())
    assert [r["message_id"] for r in conn.store.replies("Q-BBBB")] == ["r2"]
    assert conn.store.get_ask("Q-AAAA")["status"] == "open"
    g.msgs.append(m("r3", "pat", "and one: no", "2099-01-02T00:02:00Z"))
    asyncio.run(conn.poll_once())
    assert conn.store.replies("Q-AAAA")[0]["route"] == "single"
    assert len(g.sent) == 1
    out = asyncio.run(conn.wait("Q-AAAA", 0))
    assert out["status"] == "answered"


def _conn(tmp_path):
    cfg = Config("x", "t", "c", "claude@popcre.com", "me", str(tmp_path), "https://x", False)
    g = FakeGraph()

    async def create_one_on_one(a, b):
        return {"id": "chat1"}

    g.create_one_on_one = create_one_on_one
    return Connector(cfg, graph=g), g


def test_send_default_opens_ask(tmp_path):
    conn, g = _conn(tmp_path)
    out = asyncio.run(conn.send("hi?", "s1", user_id="pat"))
    assert out["ref"].startswith("Q-") and out["wake_command"]
    assert conn.store.get_ask(out["ref"])["status"] == "open"
    assert f"[{out['ref']}]" in g.sent[0]


def test_send_no_reply_opens_no_ask_and_absorbs_nothing(tmp_path):
    conn, g = _conn(tmp_path)
    out = asyncio.run(conn.send("fyi only", "s1", user_id="pat", expect_reply=False))
    assert out["ref"] is None and out["expect_reply"] is False
    assert conn.store.list_asks() == [] and conn.store.open_chat_ids() == []
    assert "[Q-" not in g.sent[0] and "fyi only" in g.sent[0]
    assert conn.store.seen("own-1")
    # a later reply from the person is not routed to anything
    g.msgs = [m("r1", "pat", "unrelated", "2099-01-04T00:00:00Z")]
    asyncio.run(conn.poll_once())
    assert len(g.sent) == 1


def test_close_ask_only_touches_that_ask(tmp_path):
    conn, g = _conn(tmp_path)
    conn.store.add_ask("Q-AAAA", "s1", "c1", "a1", "pat", "Pat", "one?", "2099-01-01T00:00:00Z")
    conn.store.add_ask("Q-BBBB", "s2", "c1", "b1", "pat", "Pat", "two?", "2099-01-01T00:00:01Z")
    assert conn.close_ask("Q-AAAA") == {"ref": "Q-AAAA", "status": "closed"}
    assert conn.store.get_ask("Q-BBBB")["status"] == "open"
    # reply now routes to the remaining single open ask, not the closed one
    g.msgs = [m("r1", "pat", "yes", "2099-01-02T00:00:00Z")]
    asyncio.run(conn.poll_once())
    assert conn.store.replies("Q-AAAA") == []
    assert conn.store.replies("Q-BBBB")[0]["route"] == "single"
    assert asyncio.run(conn.wait("Q-AAAA", 0))["status"] == "closed"


def test_close_ask_idempotent_and_rejects_unknown(tmp_path):
    import pytest
    conn, _ = _conn(tmp_path)
    conn.store.add_ask("Q-AAAA", "s1", "c1", "a1", "pat", "Pat", "one?", "2099-01-01T00:00:00Z")
    conn.close_ask("Q-AAAA")
    assert conn.close_ask("Q-AAAA")["status"] == "closed"
    with pytest.raises(ValueError):
        conn.close_ask("Q-ZZZZ")


def test_tools_registered_with_expect_reply(tmp_path):
    from fastmcp import Client
    from server import build_mcp
    conn, _ = _conn(tmp_path)

    async def go():
        async with Client(build_mcp(conn)) as c:
            tools = {t.name: t for t in await c.list_tools()}
            assert "close_ask" in tools
            assert "expect_reply" in tools["send_message"].inputSchema["properties"]
            # Owner rule 2026-12-22: coworkers are asked only in a shared group chat with Albert.
            assert "Never message a coworker privately" in c.initialize_result.instructions
            assert "never for a coworker" in tools["send_message"].description
            r = await c.call_tool("send_message", {"text": "fyi", "asker": "s", "user_id": "pat", "expect_reply": False})
            assert r.data["ref"] is None
            assert conn.store.list_asks() == []

    asyncio.run(go())
