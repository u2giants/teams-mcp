"""The long wait: main service, backup machine, and the 25-minute restart when both are gone."""

import asyncio
import json
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from starlette.testclient import TestClient

import server
from backup import SCOPES, Reader, create_backup_app
from server import Config, Connector
from teams_mcp import waiting
from teams_mcp.graph import NotSignedIn
from teams_mcp.routing import Ask
from teams_mcp.store import now_iso
from teams_mcp.waiting import make_pass, read_pass, wake_command


def cfg(tmp_path, **kw):
    return Config("x", "t", "c", "claude@popcre.com", "me", str(tmp_path), "https://main", False, **kw)


def ask(created=None, recipient=""):
    return Ask("Q-AAAA", "c1", "a1", recipient, created or now_iso(), "open")


def msg(mid, sender, text, quoted=None, created="2099-01-02T00:00:00Z"):
    return {"id": mid, "messageType": "message", "createdDateTime": created,
            "from": {"user": {"id": sender, "displayName": sender}}, "body": {"content": f"<p>{text}</p>"},
            "attachments": [{"contentType": "messageReference", "id": quoted}] if quoted else []}


class FakeGraph:
    def __init__(self, msgs=(), error=None):
        self.msgs, self.error, self.reads = list(msgs), error, 0

    def account(self):
        return None if self.error else {"username": "claude@popcre.com"}

    async def messages(self, chat_id, top=20):
        self.reads += 1
        if self.error:
            raise self.error
        return self.msgs


# ---- the signed pass ---------------------------------------------------------
def test_pass_round_trip_and_forgery():
    a = ask()
    token = make_pass("s", a)
    assert read_pass("s", token) == a
    assert read_pass("other", token) is None
    assert read_pass("", make_pass("", a)) is None
    assert read_pass("s", "") is None and read_pass("s", "x.y") is None
    body, sig = token.split(".")
    other = make_pass("s", Ask("Q-AAAA", "another-chat", "a1", "", a.created, "open")).split(".")[0]
    assert read_pass("s", f"{other}.{sig}") is None


# ---- the backup service ------------------------------------------------------
def backup_get(tmp_path, graph, a, secret="s"):
    client = TestClient(create_backup_app(cfg(tmp_path, backup_secret="s"), graph))
    return client.get("/wait?timeout=0", headers={"X-Wait-Pass": make_pass(secret, a)})


@pytest.mark.parametrize("reply", [msg("r", "pat", "yes", quoted="a1"), msg("r", "pat", "[Q-AAAA] yes")])
def test_backup_finds_quoted_or_tagged_reply(tmp_path, reply):
    r = backup_get(tmp_path, FakeGraph([reply]), ask())
    assert r.json()["status"] == "answered" and r.json()["via"] == "backup"
    assert '"status":"answered"' in r.text


def test_backup_never_guesses_or_counts_our_own_message(tmp_path):
    msgs = [msg("r1", "pat", "yes"), msg("r2", "me", "[Q-AAAA] question"), msg("r3", "pat", "[Q-BBBB] no")]
    r = backup_get(tmp_path, FakeGraph(msgs), ask(recipient="pat"))
    assert r.json() == {"status": "waiting", "ref": "Q-AAAA", "listening": True}


def test_backup_refuses_a_bad_pass_and_reads_nothing(tmp_path):
    g = FakeGraph()
    assert backup_get(tmp_path, g, ask(), secret="wrong").status_code == 404
    assert g.reads == 0


def test_backup_admits_it_cannot_read(tmp_path):
    r = backup_get(tmp_path, FakeGraph(error=NotSignedIn("no")), ask())
    assert r.status_code == 503 and r.json()["listening"] is False


def test_backup_ends_an_expired_ask(tmp_path):
    assert backup_get(tmp_path, FakeGraph(), ask("2020-01-01T00:00:00Z")).json()["status"] == "expired"


def test_backup_shares_one_read_between_waiters():
    g = FakeGraph()
    reader = Reader(g)

    async def many():
        await asyncio.gather(*(reader.messages("c1") for _ in range(5)))

    asyncio.run(many())
    assert g.reads == 1


def test_backup_signs_in_read_only_and_needs_a_secret(tmp_path):
    assert SCOPES == ["Chat.Read"]
    with pytest.raises(RuntimeError):
        create_backup_app(cfg(tmp_path), FakeGraph())


# ---- the main service --------------------------------------------------------
def test_main_says_whether_it_is_really_listening(tmp_path, monkeypatch):
    conn = Connector(cfg(tmp_path), graph=FakeGraph())
    conn.store.add_ask("Q-AAAA", "s", "c1", "a1", "", None, "q", now_iso())
    assert asyncio.run(conn.wait("Q-AAAA", 0))["listening"] is False
    asyncio.run(conn.poll_once())
    assert asyncio.run(conn.wait("Q-AAAA", 0))["listening"] is True
    monkeypatch.setattr(server, "STALE_SECONDS", -1)
    assert asyncio.run(conn.wait("Q-AAAA", 0))["listening"] is False


def test_wake_command_carries_the_backup_only_when_configured(tmp_path):
    conn = Connector(cfg(tmp_path, backup_url="https://backup", backup_secret="s"), graph=FakeGraph())
    key = conn.store.add_ask("Q-AAAA", "s", "c1", "a1", "", None, "q", now_iso())
    cmd = conn.wake_command("Q-AAAA", key)
    assert "https://backup/wait" in cmd and "https://main/wait/Q-AAAA" in cmd
    assert read_pass("s", cmd.split("X-Wait-Pass: ")[1].split("'")[0]).message_id == "a1"
    conn.cfg.backup_url = ""
    assert "X-Wait-Pass" not in conn.wake_command("Q-AAAA", key)


# ---- the real shell command against real local servers -----------------------
def bash():
    if sys.platform == "win32":  # plain "bash" can be WSL, which has its own localhost
        return shutil.which("bash", path=r"C:\Program Files\Git\bin")
    return shutil.which("bash")


needs_bash = pytest.mark.skipif(not bash() or not shutil.which("curl"), reason="needs bash and curl")
OPEN = {"status": "waiting", "listening": True}
DEAF = {"status": "waiting", "listening": False}
DONE = {"status": "answered", "replies": [{"text": 'it says "status":"closed"'}]}


class Fake:
    """Serves the given answers in order, then repeats the last one."""

    def __init__(self, *answers):
        self.hits = 0
        fake = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                a = answers[min(fake.hits, len(answers) - 1)]
                fake.hits += 1
                body = json.dumps(a, separators=(",", ":")).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.http = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.http.server_port}/wait"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()


DEAD = "http://127.0.0.1:9/wait"


def run(main, backup=DEAD):
    cmd = wake_command("Q-AAAA", "key", main, backup, "pass").replace("sleep 15", "sleep 0.1").replace("sleep 1;", "sleep 0.1;")
    p = subprocess.run([bash(), "-c", cmd], capture_output=True, text=True, timeout=40)
    return p.returncode, p.stdout


@needs_bash
def test_main_up_waits_and_never_troubles_the_backup():
    main, backup = Fake(OPEN, OPEN, DONE), Fake(DONE)
    code, out = run(main.url, backup.url)
    assert code == 0 and json.loads(out) == DONE
    assert main.hits == 3 and backup.hits == 0


@needs_bash
@pytest.mark.parametrize("main_state", ["down", "deaf"])
def test_backup_takes_over(main_state):
    backup = Fake(OPEN, DONE)
    code, _ = run(DEAD if main_state == "down" else Fake(DEAF).url, backup.url)
    assert code == 0 and backup.hits == 2


@needs_bash
def test_main_is_used_again_after_it_returns():
    main, backup = Fake(DEAF, OPEN, DONE), Fake(OPEN)
    assert run(main.url, backup.url)[0] == 0
    assert backup.hits == 1


@needs_bash
def test_both_down_falls_back_to_the_restart(monkeypatch):
    assert waiting.OUTAGE_SECONDS == 1500
    monkeypatch.setattr(waiting, "OUTAGE_SECONDS", 2)
    code, out = run(DEAD)
    assert code == 2 and "rerun to keep waiting" in out


@needs_bash
@pytest.mark.parametrize("status", ["closed", "expired"])
def test_stops_when_the_ask_is_over(status):
    assert run(Fake({"status": status}).url)[0] == 3
