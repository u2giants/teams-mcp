from datetime import datetime, timedelta, timezone
from teams_mcp.routing import Incoming, Route
from teams_mcp.store import Store


def test_ask_log_and_reply(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    ref = s.new_ref()
    key = s.add_ask(ref, "sess-1", "c1", "m1", "p", "Pat", "Q?", "2026-01-01T00:00:00Z")
    assert key and s.get_ask(ref)["asker"] == "sess-1"
    s.record_message(Incoming("m2", "c1", "p", "2026-01-02T00:00:00Z", "yes", ()), "Pat", Route("single", ref))
    assert s.get_ask(ref)["status"] == "answered"
    assert s.replies(ref)[0]["text"] == "yes"
    assert s.seen("m2") and not s.seen("m3")


def test_expiry(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    s.add_ask("Q-AAAA", "a", "c1", "m1", "p", None, "q", "2026-01-01T00:00:00.000000Z")
    assert s.expire_old(datetime(2026, 1, 20, tzinfo=timezone.utc)) == 1
    assert s.get_ask("Q-AAAA")["status"] == "expired"
    assert s.open_chat_ids() == []


def test_close_ask_status_rules(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    s.add_ask("Q-AAAA", "a", "c1", "m1", "p", None, "q", "2026-01-01T00:00:00Z")
    s.add_ask("Q-BBBB", "a", "c1", "m2", "p", None, "q", "2026-01-01T00:00:00Z")
    s.record_message(Incoming("r", "c1", "p", "2026-01-02T00:00:00Z", "y", ()), "Pat", Route("tag", "Q-BBBB"))
    assert s.close_ask("Q-AAAA") == "closed"
    assert s.close_ask("Q-BBBB") == "answered"
    assert s.close_ask("Q-NONE") is None
    assert s.open_chat_ids() == []
