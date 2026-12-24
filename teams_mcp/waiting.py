"""The background wait a session runs, and the signed pass that lets the backup machine help.

The backup holds no ask log. Everything it needs to recognise one reply travels in the pass,
signed with a secret only the two services share.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import datetime, timezone

from .routing import Ask
from .store import EXPIRE_AFTER

OUTAGE_SECONDS = 25 * 60


def make_pass(secret: str, ask: Ask) -> str:
    body = base64.urlsafe_b64encode(json.dumps(
        [ask.ref, ask.chat_id, ask.message_id, ask.recipient_id, ask.created]).encode()).decode().rstrip("=")
    return f"{body}.{_sign(secret, body)}"


def read_pass(secret: str, token: str) -> Ask | None:
    """The ask in a pass, or None when it was not signed by the main service."""
    body, _, given = token.partition(".")
    if not secret or not hmac.compare_digest(given.encode(), _sign(secret, body).encode()):
        return None
    ref, chat_id, message_id, recipient_id, created = json.loads(
        base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    return Ask(ref, chat_id, message_id, recipient_id, created, "open")


def _sign(secret: str, body: str) -> str:
    return hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()


def is_expired(ask: Ask) -> bool:
    return datetime.now(timezone.utc) - datetime.fromisoformat(ask.created.replace("Z", "+00:00")) > EXPIRE_AFTER


def wake_command(ref: str, key: str, url: str, backup_url: str = "", backup_pass: str = "") -> str:
    """Wait for as long as the ask is open. Exit 0 = reply, 3 = ask ended, 2 = nothing is listening.

    Main service first; the backup is asked only while the main one is down or cannot read Teams.
    With neither, it stops after 25 minutes so the session restarts it (the original behaviour).
    """
    def check(header: str, address: str) -> str:
        return (f"r=$(curl -s -m 70 -H '{header}' '{address}'); case \"$r\" in "
                "*'\"status\":\"answered\"'*) echo \"$r\"; exit 0;; "
                "*'\"status\":\"closed\"'*|*'\"status\":\"expired\"'*) echo \"$r\"; exit 3;; "
                "*'\"listening\":true'*) s=$SECONDS; sleep 1; continue;; esac; ")

    backup = check(f"X-Wait-Pass: {backup_pass}", backup_url) if backup_url and backup_pass else ""
    return (f"s=$SECONDS; while :; do {check(f'X-Wait-Key: {key}', url)}{backup}"
            f"if [ $((SECONDS-s)) -ge {OUTAGE_SECONDS} ]; then "
            f"echo 'no listener reachable for 25 min while waiting on {ref}; rerun to keep waiting'; exit 2; fi; "
            "sleep 15; done")
