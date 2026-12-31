---
summary: Live ids, how to use, re-sign-in, rotate, and fully undo the Teams MCP connector.
kind: ops
status: current
read-when: Operating, re-signing, rotating or removing the Teams connector
---

# Operations — Teams MCP connector

## Live ids (created 2026-12-13 EST)

| Thing | Value |
|---|---|
| Public URL | `https://teams-mcp.designflow.app/mcp` (health: `/healthz`) |
| Coolify project / app | `fp5ywlc11i0m6pd4tzruaad4` / `marhf2jcggcujcdwedf7tltu` (server `onwp0kd7w1w74w9yeotnoihp`) |
| Coolify volume | `marhf2jcggcujcdwedf7tltu-teams-mcp-data` → `/data` (`teams.db` ask log, `msal_cache.json` refresh token) |
| DNS | Cloudflare `designflow.app` A `teams-mcp` → 178.156.180.212, unproxied, record id `70a5ebc8e6f0e04661ab503d44d7cb69` |
| Entra app | "Claude Teams MCP (claude@popcre.com)", appId `4d200dd5-f0ee-44d8-bd9c-faf4b8305acb`, object `b5957844-c6fd-4bc5-9759-b9881e3f6459` |
| Service principal | `0eaafed2-9448-432c-ac6f-2096a578cf4e`, assignment required, only claude@ assigned |
| Consent grant | oauth2PermissionGrant `0v6qDkiULEOsbyCWpXjPTrqJKNkBgfpBrYneOdeSB6cTmyHdeJp7RrwXXKhHdkl1` (Principal = claude@) |
| Bearer token | 1Password `vibe_coding` "Teams MCP connector bearer token (claude@popcre.com, production)" `xjus4hqvbqrrqfrko55r5jjrla`, field `password` = Coolify env `MCP_BEARER_TOKEN` |
| Account password | 1Password `qqitq5b272hjt7r2nytfgaylgu` (only for a human doing the device-code sign-in) |
| GitHub | repo secret `COOLIFY_API_TOKEN`, repo variable `COOLIFY_APP_UUID` |
| Client wiring | popcre/ai-devops `bin/setup-machine.ps1` + `bin/setup-secrets.sh` catalog `teams`, `config/mcp.env.example` `TEAMS_MCP_TOKEN` (PR popcre/ai-devops#3511) |

Display name of claude@popcre.com: "Albert's Claude" (renamed 2026-12-13 at Albert's request).

## How a session uses it

Owner rule 2026-12-22: never message a coworker privately. Ask only in the shared group chat with
that person, Albert Hazan and Albert's Claude, titled `<Name>+Claude+Albert` (for example
`Carlos+Claude+Albert`). `user_id` (a private chat) is for Albert himself only. The rule gives no
permission to send. If Albert asks for a new group, `create_group_chat(user_ids, topic)` creates it from
claude@, always including Albert, and reuses a group with the same name and members. `create_chat` makes
only a private one.

1. `list_chats()` → the group's `chat_id`, matched by topic and members.
2. `send_message(text, asker="<session name>", chat_id=...)` → `ref` (`Q-XXXX`) and `wake_command`.
3. Run `wake_command` with the Bash tool, `run_in_background: true`. It waits as long as the question
   is open (7 days at most; Albert approved waits longer than 30 minutes for this on 2026-12-24) and
   Claude Code re-invokes the session when it exits: 0 = reply JSON, 3 = question closed or expired,
   2 = no listener reachable for 25 minutes, so run it again. Waiting uses no AI.
3a. Notification only (no reply wanted): `send_message(..., expect_reply=false)` opens no ask and returns `ref: null`.
    Close a stale open ask with `close_ask(ref)` (status becomes `closed`; answered/expired asks are untouched).
4. Short in-turn wait: `wait_for_reply(ref)` (≤ 50 s). History: `get_replies`, `list_asks`.

`read_messages` and `get_replies` return supported inline and attached images alongside the original text fields (3 MB per image, 5 per message, 10 per call). Inline images use delegated `Chat.Read`. The connector requests the delegated scopes `Files.Read` and `Files.Read.All`. Attached images use delegated `Files.Read.All`, admin-consented on 2026-12-17 for claude@ only under Principal grant `0v6qDkiULEOsbyCWpXjPTrqJKNkBgfpBrYneOdeSB6cTmyHdeJp7RrwXXKhHdkl1`. It reaches only files shared with claude@. Attachment downloads denied with 401 or 403 count as skipped with reason `needs_permission`.

Routing: Teams reply/quote → tag `[Q-XXXX]` in the text → the only open question to that
person in that chat → otherwise Claude posts one clarification listing the open tags and
routes nothing. Open questions expire after 7 days.
A question sent to a group chat with only `chat_id` has no single recipient: a reply reaches it
only when the person uses Teams reply/quote on it or types its tag. Nothing is guessed.
Plain `https://` addresses in a message are sent as clickable links; everything else is escaped.

## Requests for new merchandise values

`send_value_request` is the only way to ask Carlos to request a new MG02 or MG03 value (owner decision
2026-12-31, Q244: an automatic checker, not a person, releases these messages). The server reads live ColdLion
and DesignFlow's parents itself, then sends exactly the text it was given or refuses it and says why. It stores no
approval. `dry_run=true` checks and sends nothing. Form and rules: `teams_mcp/value_request.py`.

| Setting (Coolify env) | Value |
|---|---|
| `COLDLION_API_KEY` | 1Password "Coldlion ERP API key x5.coldlion.com", field `credential` (the key DesignFlow's nightly copy uses) |
| `VALUE_TREE_DSN` | sign-in of `merch_value_reader`, which can run `api.merch_value_tree()` and nothing else (popcre/shared-db#8788) |

Without either setting every value request is refused; ordinary messages do not depend on them.
`teams_mcp/mg_precheck.py` is an exact copy of popcre/ai-devops `skills/shared/coldlion-mg-changes/mg_precheck.py`:
change it there, then copy it here.
A code linked to two parents gets a second value only when its split is recorded in `SPLITS` in
`value_request.py`, with the work-issue comment that decides it. A message cannot declare a split.
It stops mistakes, not deliberate tampering: every session shares this server's token and the GitHub sign-in.

## Backup listener

| Thing | Value |
|---|---|
| Machine | edge-dev4, WSL, system units `teams-backup` and `teams-backup-tunnel` (`deploy/`) |
| Address | `https://teams-mcp-backup.designflow.app` (health: `/healthz`, shows `signed_in`) |
| Files | `/etc/teams-backup/env` (`BACKUP_WAIT_SECRET`), `/etc/teams-backup/tunnel`, `/var/lib/teams-backup` (its own sign-in); all root-only |
| Main service settings | Coolify env `BACKUP_URL`, `BACKUP_WAIT_SECRET` (same value as on the backup) |

`wake_command` asks the main service first. If that is down, or up but not reading Teams
(`"listening": false`), it asks the backup, and returns to the main service as soon as that works.
If neither answers for 25 minutes it exits 2, the original restart method.

The backup only reads (`Chat.Read`, own sign-in) and keeps no ask log: the wait command carries a signed
pass naming the one question. It accepts a reply only by Teams reply/quote or tag. Untagged replies wait
for the main service, which reads the last 20 messages of each chat when it returns. The backup covers
waiting only: sending and the other tools need the main service. Commands issued before
`BACKUP_URL` was set have no backup.

Sign it in (a person enters the code as `claude@popcre.com`), then nothing needs restarting but the service:
`sudo docker run --rm --env-file /etc/teams-backup/env -v /var/lib/teams-backup:/data ghcr.io/u2giants/teams-mcp:main python backup.py login`
and `sudo systemctl restart teams-backup`. The restart also installs the newest image.

## Re-sign-in (refresh token lost or revoked)

`POST /admin/login/start` with the bearer token returns a device code; a human opens
`https://login.microsoft.com/device`, enters it and signs in as `claude@popcre.com`. Any
other account is refused and dropped. `GET /admin/login/status` shows the result.

## Rotate the bearer token

New value in the 1Password item → Coolify env `MCP_BEARER_TOKEN` → restart app → on each
machine delete `~/.config/ai-devops/mcp-secrets.dpapi.json` (derived cache) or wait for its expiry.

## Full undo

1. Clients: revert popcre/ai-devops#3511 and rerun the dotfiles sync (or remove `teams` from
   `~/.claude.json` `mcpServers` and `TEAMS_MCP_TOKEN` from `~/.config/ai-devops/mcp.env`).
2. Coolify: delete application `marhf2jcggcujcdwedf7tltu` (with its volume) and project `fp5ywlc11i0m6pd4tzruaad4`.
3. DNS: delete Cloudflare record `70a5ebc8e6f0e04661ab503d44d7cb69`.
4. Entra: `az ad app delete --id 4d200dd5-f0ee-44d8-bd9c-faf4b8305acb` (removes SP, assignment and grant);
   optionally revoke claude@ sessions: `az rest -m post -u https://graph.microsoft.com/v1.0/users/dd219b13-9a78-467b-bc17-5ca847764975/revokeSignInSessions`.
5. 1Password: archive item `xjus4hqvbqrrqfrko55r5jjrla`. GitHub: archive `u2giants/teams-mcp`.
The claude@ account, its licence and the send-as-Albert grant are separate and untouched.
