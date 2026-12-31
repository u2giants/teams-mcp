"""Requests for new merchandise values. Every product, value and chat here is made up; nothing is sent anywhere."""

import asyncio

import pytest

from server import Config, Connector
from teams_mcp import value_request

ME = "dd219b13-9a78-467b-bc17-5ca847764975"
GROUP = "19:group@thread.v2"
LINE = "Please request Cork as a new MG03 under J Object > F4 Figural (EH001, Tabletop)."
TEXT = f"Hi @Carlos Example, this is Albert's Claude. Four sculptures have no fitting value.\n\n{LINE}\n\nThank you!"


def chat(ident=GROUP, topic="Carlos+Claude+Albert", names=("Carlos Example", "Albert Hazan", "Albert's Claude"), kind="group"):
    return {"id": ident, "chatType": kind, "topic": topic, "members": [{"displayName": name} for name in names]}


CHATS = [
    chat(),
    chat("other", "Fern+Claude+Albert", ("Fern Example", "Albert Hazan", "Albert's Claude")),
    chat("posing", names=("Fern Example", "Albert Hazan", "Albert's Claude")),
    chat("private", kind="oneOnOne"),
    chat("no-albert", names=("Carlos Example", "Albert's Claude")),
]


def node(kind, code, name, parent, division="EH001", category="Tabletop", items="1"):
    return {"division": division, "mg_type": kind, "category": category, "code": code, "name": name, "parent": parent,
            "items": items}


TREE = [node("02", "F4", "Figural", "J Object"), node("02", "B1", "Bookend", "J Object"),
        node("03", "G1", "Glass", "J Object > F4 Figural"), node("03", "R1", "Resin", "J Object > B1 Bookend"),
        node("02", "F4", "Figural", "J Object", "SP001")]


def live(code, name, kind="03", active="Y"):
    return {"div": "EH001", "type": kind, "code": code, "name": name, "cat": "Tabletop", "active": active}


CODES = [live("G1", "Glass"), live("R1", "Resin"), live("F4", "Figural", "02")]


class Graph:
    def __init__(self):
        self.sent = []

    async def list_chats(self, top=50):
        return CHATS

    async def send(self, chat_id, body, **extra):
        self.sent.append((chat_id, body))
        return {"id": f"m{len(self.sent)}", "createdDateTime": "2026-12-31T17:00:00Z", "body": {"content": body}}


@pytest.fixture
def conn(tmp_path):
    made = Connector(Config("x", "t", "c", "claude@popcre.com", ME, str(tmp_path), "https://x", False), graph=Graph())
    made.facts = lambda types: (CODES, TREE)
    return made


def ask(conn, text=TEXT, chat_id=GROUP, **more):
    return asyncio.run(conn.send_value_request(text, "a session", chat_id, **more))


def refused(conn, *args, **more):
    result = ask(conn, *args, **more)
    assert result["sent"] is False and result["stops"] and conn.graph.sent == [] and conn.store.list_asks() == [], args
    return " ".join(result["stops"])


def test_a_correct_request_is_sent_once_and_word_for_word(conn):
    result = ask(conn)
    assert result["sent"] and result["ref"] and result["wake_command"]
    (chat_id, body), = conn.graph.sent
    assert chat_id == GROUP and "Please request Cork as a new MG03 under J Object &gt; F4 Figural (EH001, Tabletop)." in body
    assert conn.store.list_asks()[0]["text"] == TEXT
    again = ask(conn)
    assert not again["sent"] and result["ref"] in again["stops"][0] and len(conn.graph.sent) == 1


def test_two_calls_at_once_send_one_message(conn):
    async def both():
        return await asyncio.gather(*(conn.send_value_request(TEXT, "s", GROUP) for _ in range(2)))
    assert sorted(result["sent"] for result in asyncio.run(both())) == [False, True]


def test_a_dry_run_sends_nothing(conn):
    result = ask(conn, dry_run=True)
    assert result == {"sent": False, "clean": True, "stops": [], "notes": []}
    assert conn.graph.sent == [] and conn.store.list_asks() == []


@pytest.mark.parametrize("chat_id", ["other", "posing", "private", "no-albert", "unknown"])
def test_a_wrong_or_private_recipient_is_refused(conn, chat_id):
    assert "shared group" in refused(conn, chat_id=chat_id)


@pytest.mark.parametrize("text", [
    LINE.replace("Cork", "Glass"),                                  # exists there already
    LINE.replace("EH001, Tabletop", "SP001, Tabletop"),             # SP001 makes no Tabletop
    LINE.replace("EH001, Tabletop", "EH001, Wall"),                 # Object is no Wall type
    LINE.replace("F4 Figural", "V1 Vase"),                          # no such MG02
    LINE.replace("F4 Figural", "B1 Figural"),                       # code and name disagree
    LINE.replace("J Object > F4 Figural", "J Object"),              # half a parent
    LINE.replace("MG03", "MG02"),                                   # an MG02 has one parent
    "Please request Figural as a new MG02 under J Object (EH001, Tabletop).",
])
def test_a_broken_rule_is_refused(conn, text):
    refused(conn, text)


@pytest.mark.parametrize("text", [
    "Please request Cork for generic Object > Figural.",
    TEXT + " Also request Felt.", TEXT + "\nPlease add Felt too.", TEXT + "\nAnd Felt for Object > Bookend.",
    TEXT + "\nThe same for SP001.", TEXT + "\nFelt as well.", TEXT + "\nAnd Felt too", TEXT + "\nRemove Glass.", TEXT + "\nPlease switch off Resin.",
    TEXT + "\ncreate | EH001 | MG03 | Felt", LINE + " Felt too.", f"{LINE}\n{LINE}",
    TEXT.replace("Cork", "Cork, Felt"), TEXT.replace("request Cork", "requ\u200best Cork"),
    TEXT + "\nPlease re\u200bquest Felt.", TEXT + "\nPlease \uff52equest Felt.",
    LINE.replace("(EH001", "(EP001"), LINE.replace("new MG03", "new MG01"), "",
])
def test_changed_or_added_text_is_refused(conn, text):
    refused(conn, text)


@pytest.mark.parametrize("facts", [([], TREE), (CODES, []), ([live("F4", "Figural", "02")], TREE), OSError("secret-host")])
def test_missing_facts_never_pass(conn, facts):
    def read(types):
        if isinstance(facts, Exception):
            raise facts
        return facts
    conn.facts = read
    assert "secret-host" not in refused(conn)


def test_a_value_coldlion_has_without_a_parent_is_refused(conn):
    conn.facts = lambda types: ([*CODES, live("K1", "Cork", active="N")], TREE)
    refused(conn)


def test_the_same_name_under_another_parent_passes_and_says_so(conn):
    result = ask(conn, LINE.replace("Cork", "Resin"))
    assert result["sent"] and result["notes"]


def test_a_new_mg02_and_a_list_pass(conn):
    text = "Hi Carlos.\n- Please request Vase as a new MG02 under J Object (EH001, Tabletop).\n- " + LINE
    assert ask(conn, text, dry_run=True)["clean"]


def test_ordinary_sends_are_untouched(conn):
    conn.facts = None
    assert asyncio.run(conn.send("Which finish is this sample?", "s", chat_id=GROUP))["ref"]


def test_the_message_is_never_logged(conn, caplog):
    caplog.set_level("INFO")
    ask(conn)
    assert "Cork" not in caplog.text


def test_only_the_asked_types_are_read(conn):
    seen = []
    conn.facts = lambda types: seen.append(types) or (CODES, TREE)
    ask(conn, dry_run=True)
    assert seen == [{"03"}] and value_request.read(TEXT)[0][0]["name"] == "Cork"


def test_a_parent_that_coldlion_has_switched_off_is_refused(conn):
    for codes in ([live("G1", "Glass"), live("F4", "Figural", "02", "N")], [live("G1", "Glass")]):
        conn.facts = lambda types, codes=codes: (codes, TREE)
        assert "not switched on" in refused(conn)


def test_a_value_with_this_name_and_no_full_parent_is_placed_first(conn):
    conn.facts = lambda types: ([*CODES, live("K9", "Cork")], [*TREE, node("03", "K9", "Cork", "K1 ")])
    assert "place that one first" in refused(conn)
    conn.facts = lambda types: ([*CODES, live("K9", "Cork")], TREE)
    assert "has no parent in DesignFlow yet" in refused(conn)


def test_the_mg02_values_are_always_read(monkeypatch):
    monkeypatch.setattr(value_request, "codes", lambda types: sorted(types))
    monkeypatch.setattr(value_request, "tree", lambda: TREE)
    assert value_request.facts({"03"}) == (["02", "03"], TREE)


def test_a_parent_may_have_brackets_in_its_name(conn):
    conn.facts = lambda types: ([*CODES, live("B2", "Bin (shelftop)", "02")], [*TREE, node("02", "B2", "Bin (shelftop)", "J Object")])
    line = LINE.replace("F4 Figural", "B2 Bin (shelftop)")
    for wrong in ("B2 Bin (tall)", "B2 Bin (shelftop) or F4 Figural", "B2 Bin (shelftop) (large)", "B2 Bin ()", "B2 Bin (shelftop"):
        assert refused(conn, text=line.replace("B2 Bin (shelftop)", wrong))
    assert ask(conn, text=line)["sent"]


def test_only_a_recorded_split_allows_a_second_value_for_a_shared_mg02(conn):
    line = "Please request Chest as a new MG02 under {} ({}, Storage)."

    def shared(division, *parents):
        code = {**live("C1", "Chest", "02"), "div": division, "cat": "Storage"}
        tree = [node("02", "C1", "Chest", parent, division, "Storage", "0") for parent in parents]
        conn.facts = lambda types: ([code], [*tree, node("02", "B1", "Bin", "N Soft storage", division, "Storage"),
                                             node("02", "B2", "Box", "P Hard storage", division, "Storage")])

    shared("SP001", "N Soft storage", "P Hard storage")
    assert "own value" in refused(conn, text=line.format("N Soft storage", "SP001"))
    shared("SP001", "P Hard storage")  # the code is no longer linked to the parent that keeps it
    assert "not linked to another parent" in refused(conn, text=line.format("P Hard storage", "SP001"))
    shared("EH001", "N Soft storage", "P Hard storage")  # no split recorded there
    assert "own value" in refused(conn, text=line.format("P Hard storage", "EH001"))
    shared("SP001", "N Soft storage", "P Hard storage")
    assert ask(conn, text=line.format("P Hard storage", "SP001"))["sent"]
