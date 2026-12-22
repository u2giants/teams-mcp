import asyncio

import pytest

from server import ALBERT_USER_ID, Config, Connector

ME = "dd219b13-9a78-467b-bc17-5ca847764975"
PAT = "00000000-0000-0000-0000-000000000001"
SAM = "00000000-0000-0000-0000-000000000002"


class Graph:
    def __init__(self, chats=()):
        self.chats, self.created = list(chats), []

    async def list_chats(self, top=50):
        return self.chats

    async def create_group(self, user_ids, topic):
        self.created.append((user_ids, topic))
        return {"id": "new"}


def _create(tmp_path, graph, ids, topic="Pat+Claude+Albert"):
    cfg = Config("x", "t", "c", "claude@popcre.com", ME, str(tmp_path), "https://x", False)
    return asyncio.run(Connector(cfg, graph=graph).create_group(ids, topic))


def _group(*ids, topic="Pat+Claude+Albert"):
    return {"id": "old", "chatType": "group", "topic": topic, "members": [{"userId": i} for i in ids]}


def test_group_always_includes_albert_and_claude(tmp_path):
    g = Graph()
    assert _create(tmp_path, g, [PAT, SAM]) == {"chat_id": "new", "created": True}
    assert set(g.created[0][0]) == {ME, ALBERT_USER_ID, PAT, SAM} and len(g.created[0][0]) == 4


def test_same_name_and_members_is_reused(tmp_path):
    g = Graph([_group(ME, ALBERT_USER_ID, PAT)])
    assert _create(tmp_path, g, [PAT]) == {"chat_id": "old", "created": False}
    assert g.created == []


def test_same_name_with_other_members_is_not_reused(tmp_path):
    g = Graph([_group(ME, ALBERT_USER_ID, PAT, SAM)])
    assert _create(tmp_path, g, [PAT])["created"] is True


@pytest.mark.parametrize("ids,topic", [
    ([], "x"), ([ALBERT_USER_ID, ME], "x"), ([PAT], "  "), (["pat@popcre.com"], "x"), (["1')/x"], "x")])
def test_bad_requests_create_nothing(tmp_path, ids, topic):
    g = Graph()
    with pytest.raises(ValueError):
        _create(tmp_path, g, ids, topic)
    assert g.created == []
