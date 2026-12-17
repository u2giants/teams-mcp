import asyncio
import base64
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastmcp import Client

from server import Config, Connector, build_mcp
from teams_mcp.graph import GraphClient, ImageTooLarge
from teams_mcp.images import MAX_IMAGE_BYTES, image_paths

CHAT = "19:a@thread.v2"
GRAPH_CHAT = "/chats/19%3Aa%40thread.v2"
CREATED = "2099-01-02T00:00:00Z"


def message(mid, *images, attachments=None):
    inline = "".join(f'<img src="../hostedContents/{name}/$value">' for name in images)
    return {
        "id": mid, "messageType": "message", "createdDateTime": CREATED,
        "from": {"user": {"id": "pat", "displayName": "Pat"}},
        "body": {"content": f"<p>Here is the screenshot.</p>{inline}"},
        "attachments": attachments or [],
    }


def attachment(name):
    return {"contentType": "reference", "name": name, "contentUrl": f"https://pop.sharepoint.com/{name}"}


def make_connector(tmp_path, messages):
    graph = AsyncMock(spec=GraphClient)
    graph.messages.return_value = messages
    graph.image_bytes.return_value = (b"image bytes", "image/png")
    cfg = Config("token", "t", "c", "claude@popcre.com", "me", str(tmp_path), "https://x", False)
    return Connector(cfg, graph=graph)


def call_tool(conn, name, args):
    async def run():
        async with Client(build_mcp(conn)) as client:
            return await client.call_tool(name, args)
    return asyncio.run(run())


def test_extracts_only_hosted_images_belonging_to_the_message():
    msg = message("m1", "relative")
    msg["body"]["content"] += (
        "<IMG SRC='https://graph.microsoft.com/v1.0/chats/19%3Aa%40thread.v2/messages/m1/"
        "hostedContents/full%2Fid/$value?x=1&amp;y=2'/>"
        '<img src="https://graph.microsoft.com/v1.0/chats/19:a@thread.v2/messages/other/hostedContents/x/$value">'
        '<img src="https://example.org/hostedContents/x/$value">'
        '<img src="../hostedContents/relative/$value">'
    )
    assert image_paths(msg, CHAT) == [
        (f"{GRAPH_CHAT}/messages/m1/hostedContents/relative/$value", False),
        (f"{GRAPH_CHAT}/messages/m1/hostedContents/full%2Fid/$value", False),
    ]


def test_filters_attachments_by_type_and_extension():
    names = ["a.PNG", "b.jpg", "c.jpeg", "d.gif", "e.webp"]
    msg = message("m1", attachments=[
        *map(attachment, names), attachment("photo.png.exe"), attachment("photo.svg"),
        {**attachment("ignored.png"), "contentType": "messageReference"},
    ])
    paths = image_paths(msg, CHAT)
    assert len(paths) == len(names)
    for (path, is_file), name in zip(paths, names, strict=True):
        encoded = path.removeprefix("/shares/u!").removesuffix("/driveItem/content")
        assert is_file and path == f"/shares/u!{encoded}/driveItem/content"
        assert base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode() == attachment(name)["contentUrl"]


def test_read_messages_preserves_text_and_old_fields(tmp_path):
    quoted = {"contentType": "messageReference", "id": "q1"}
    conn = make_connector(tmp_path, [message("m1", "one", attachments=[quoted]), message("m2")])
    result = call_tool(conn, "read_messages", {"chat_id": CHAT})
    old_row = {"message_id": "m1", "from": "Pat", "created": CREATED, "text": "Here is the screenshot.", "quotes": ["q1"]}
    rows = [dict(old_row, image_count=1), dict(old_row, message_id="m2", quotes=[], image_count=0)]
    assert result.structured_content == {"result": rows}
    assert json.loads(result.content[0].text) == rows
    assert len(result.content) == 2
    assert result.content[1].mimeType == "image/png"
    assert base64.b64decode(result.content[1].data) == b"image bytes"


def test_image_caps_are_shared_across_messages(tmp_path):
    conn = make_connector(tmp_path, [message(str(i), *map(str, range(6))) for i in range(3)])
    result = call_tool(conn, "read_messages", {"chat_id": CHAT})
    rows = json.loads(result.content[0].text)
    assert [row["image_count"] for row in rows] == [5, 5, 0]
    assert [row["images_skipped"] for row in rows] == [1, 1, 6]
    assert len(result.content) == 11 and conn.graph.image_bytes.await_count == 10


@pytest.mark.parametrize("status", [401, 403])
def test_failed_fetches_are_skipped_and_attachment_permission_is_reported(tmp_path, status):
    conn = make_connector(tmp_path, [
        message("m1", "oversize", "unavailable", "unsupported", "ok", attachments=[attachment("file.png")])
    ])
    request = httpx.Request("GET", "https://graph.microsoft.com")
    response = httpx.Response(status, request=request)
    conn.graph.image_bytes.side_effect = [
        (b"x" * (MAX_IMAGE_BYTES + 1), "image/png"), RuntimeError("fetch failed"),
        (b"svg", "image/svg+xml"), (b"ok", "image/gif"),
        httpx.HTTPStatusError("denied", request=request, response=response),
    ]
    result = call_tool(conn, "read_messages", {"chat_id": CHAT})
    row = json.loads(result.content[0].text)[0]
    assert row["image_count"] == 1 and row["images_skipped"] == 4
    assert row["image_skip_reasons"] == {"needs_permission": 1}
    assert [block.type for block in result.content] == ["text", "image"]


def test_get_replies_hydrates_existing_rows_and_preserves_stored_text(tmp_path):
    msg = message("m1", "one")
    quoted = {"contentType": "messageReference", "id": "ask"}
    conn = make_connector(tmp_path, [msg, message("m2", attachments=[quoted])])
    conn.store.add_ask("Q-AAAA", "session", CHAT, "ask", "pat", "Pat", "Screenshot?", "2099-01-01T00:00:00Z")
    asyncio.run(conn.poll_once())
    original = conn.store.replies("Q-AAAA")
    latest = {**msg, "body": {"content": '<p>Edited.</p><img src="../hostedContents/one/$value">'}}
    conn.graph.message.side_effect = [latest, RuntimeError("deleted reply")]
    result = call_tool(conn, "get_replies", {"ref": "Q-AAAA"})
    assert result.structured_content == {
        "ref": "Q-AAAA", "status": "answered", "asker": "session",
        "replies": [dict(original[0], image_count=1), dict(original[1], image_count=0)],
    }
    assert json.loads(result.content[0].text) == result.structured_content
    assert result.content[1].type == "image"
    assert [call.args for call in conn.graph.message.await_args_list] == [(CHAT, "m1"), (CHAT, "m2")]


def test_graph_download_follows_file_redirect_without_bearer_and_caps_stream():
    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"four"
            yield b"more"

    def respond(request):
        if request.url.host == "graph.microsoft.com":
            assert request.headers["authorization"] == "Bearer mocked"
            if request.url.path.startswith("/v1.0/shares/"):
                return httpx.Response(302, headers={"Location": "https://download.example/image"})
            return httpx.Response(200, headers={"Content-Type": "image/png"}, stream=Stream())
        assert request.url.host == "download.example" and "authorization" not in request.headers
        return httpx.Response(200, headers={"Content-Type": "IMAGE/WEBP; example=1"}, content=b"12345")

    async def run():
        graph = GraphClient.__new__(GraphClient)
        graph.token = lambda: "mocked"
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as graph._http:
            assert await graph.image_bytes("/shares/u!test/driveItem/content", 5) == (b"12345", "image/webp")
            with pytest.raises(ImageTooLarge):
                await graph.image_bytes("/chats/chat/messages/msg/hostedContents/one/$value", 5)

    asyncio.run(run())
