import asyncio

from server import Config, Connector, add_mentions, html_from_text
from teams_mcp.routing import text_from_html

MEMBERS = [{"userId": "c1", "displayName": "Carlos Corral"}, {"userId": "a1", "displayName": "Albert Hazan"}]


def test_member_name_becomes_a_mention():
    body, mentions = add_mentions(html_from_text("Hi @Carlos Corral, ok?"), MEMBERS)
    assert body == 'Hi <at id="0">Carlos Corral</at>, ok?'
    assert mentions == [{"id": 0, "mentionText": "Carlos Corral", "mentioned": {"user": {
        "id": "c1", "displayName": "Carlos Corral", "userIdentityType": "aadUser"}}}]


def test_strangers_emails_and_links_are_left_alone():
    for text in ("@Pat Smith", "x@Carlos Corral", "Carlos Corral", "https://a.example/@Albert"):
        body = html_from_text(text)
        assert add_mentions(body, MEMBERS + [{"userId": "z", "displayName": "Albert"}]) == (body, [])


def test_send_passes_the_mention_to_graph(tmp_path):
    calls = []

    class Graph:
        async def list_chats(self, top=50):
            return [{"id": "g", "members": MEMBERS + [{"userId": "me", "displayName": "Albert's Claude"}]}]

        async def send(self, chat_id, body, mentions=None):
            calls.append((body, mentions))
            return {"id": f"own-{len(calls)}", "createdDateTime": "2099-01-01T00:00:00Z"}

    cfg = Config("x", "t", "c", "claude@popcre.com", "me", str(tmp_path), "https://x", False)
    conn = Connector(cfg, graph=Graph())
    out = asyncio.run(conn.send("@Carlos Corral hi", "s", chat_id="g"))
    assert text_from_html(calls[0][0]) == f"[{out['ref']}] Carlos Corral hi"
    assert calls[0][1][0]["mentioned"]["user"]["id"] == "c1"
    asyncio.run(conn.send("no tag", "s", chat_id="g", expect_reply=False))
    assert calls[1] == ("<p>no tag</p>", None)
