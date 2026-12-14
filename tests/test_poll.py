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
