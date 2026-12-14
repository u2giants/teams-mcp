from starlette.testclient import TestClient
from server import Config, Connector, create_app
from teams_mcp.graph import GraphClient


def make(tmp_path):
    cfg = Config("secret-token", "t", "c", "claude@popcre.com", "me", str(tmp_path), "https://x", False)
    conn = Connector(cfg, graph=GraphClient.__new__(GraphClient))
    conn.graph.login_state = {"state": "idle"}
    conn.graph._app = type("A", (), {"get_accounts": lambda self: []})()
    conn.graph.allowed_upn = "claude@popcre.com"
    return conn, TestClient(create_app(cfg, conn, start_poller=False))


def test_healthz_public(tmp_path):
    _, c = make(tmp_path)
    assert c.get("/healthz").status_code == 200


def test_mcp_requires_bearer(tmp_path):
    _, c = make(tmp_path)
    assert c.post("/mcp", json={}).status_code == 401
    assert c.post("/mcp", json={}, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.get("/admin/login/status").status_code == 401
    r = c.get("/admin/login/status", headers={"Authorization": "Bearer secret-token"})
    assert r.status_code == 200 and r.json()["signed_in_as"] is None


def test_wait_rejects_bad_key(tmp_path):
    conn, c = make(tmp_path)
    key = conn.store.add_ask("Q-AAAA", "a", "c1", "m1", "p", None, "q", "2026-01-01T00:00:00Z")
    assert c.get("/wait/Q-AAAA?timeout=0", headers={"X-Wait-Key": "nope"}).status_code == 404
    assert c.get("/wait/Q-ZZZZ?timeout=0", headers={"X-Wait-Key": key}).status_code == 404
    r = c.get("/wait/Q-AAAA?timeout=0", headers={"X-Wait-Key": key})
    assert r.status_code == 200 and r.json()["status"] == "waiting"


def test_refuses_wrong_upn(tmp_path):
    g = GraphClient.__new__(GraphClient)
    g.allowed_upn = "claude@popcre.com"
    g._app = type("A", (), {"get_accounts": lambda self: [{"username": "Albert@popcre.com"}]})()
    assert g.account() is None
