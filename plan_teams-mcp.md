---
summary: Build, deploy and prove a hosted MCP connector that lets every Claude session use Microsoft Teams as claude@popcre.com, with reply routing and wake-up.
kind: plan
status: current
read-when: Working on the Teams connector, its sign-in, routing, deploy, or undo
---

# Plan — Teams MCP connector (`claude@popcre.com`)

Handoff for this plan: [HANDOFF.d/20261214T0300Z-edge-dev4-claude-teams-mcp.md](HANDOFF.d/20261214T0300Z-edge-dev4-claude-teams-mcp.md).
Tracking issue: see STATUS row 0.

## STATUS (read first — a fresh session starts at the first row not ✅)

| # | Step | State | Evidence |
|---|------|-------|----------|
| 0 | Repo `u2giants/teams-mcp` + tracking issue | ✅ 2026-12-13 | https://github.com/u2giants/teams-mcp/issues/1 |
| 1 | Entra app registration (public client, delegated scopes, admin consent for claude@ only, assignment required) | ✅ 2026-12-13 | ids in docs/operations.md; re-check: `az rest -m get -u "https://graph.microsoft.com/v1.0/oauth2PermissionGrants?$filter=clientId eq '0eaafed2-9448-432c-ac6f-2096a578cf4e'"` |
| 2 | Server code + unit tests | ✅ 2026-12-13 | commit fdfe2f0; `uv run pytest -q` (17 passed) |
| 3 | CI: test → GHCR image → Coolify deploy | ✅ 2026-12-13 | run 49203084975; deploy step active via vars.COOLIFY_APP_UUID |
| 4 | Coolify app `teams-mcp` + DNS `teams-mcp.designflow.app` + bearer token in 1Password | ✅ 2026-12-13 | `curl https://teams-mcp.designflow.app/healthz` → ok; unauthenticated POST /mcp → 401 |
| 5 | One-time delegated sign-in (device code) as claude@popcre.com | ✅ 2026-12-13 11:11 PM EST | `/admin/login/status` → signed_in claude@popcre.com (an attempt as albert@ was correctly refused) |
| 6 | Connector added to Claude Code on edge-dev4; dotfiles catalog entry in popcre/ai-devops | ✅ 2026-12-13 | edge-dev4 launcher connects; https://github.com/popcre/ai-devops/pull/3511 merged |
| 7 | Live proof: test message to Albert only, his reply wakes the asking session | ✅ 2026-12-13 11:13 PM EST | ask Q-A87P (`get_replies`), reply routed `single`; background wake_command exited and re-invoked the asking session within ~1 min |
| 8 | Undo + design on the issue; portable memory fact | ✅ 2026-12-13 | issue #1 comments; docs/operations.md; memory `teams-mcp-connector` |
| 9 | Return Teams chat images from `read_messages` and `get_replies` | ✅ 2026-12-17 1:23 PM EST (inline images); attachments: Files.Read.All consented 2026-12-17 | PR #4 (f3e2db3), CI run 50124788044; test image message 1797531793260 in the Albert-only chat read back via `read_messages` with `image_count: 1` and the image visible |

## 1. Ultimate goal

Albert (owner of POP Creations) wants his Claude sessions to be able to ask a
coworker a question on Microsoft Teams and get the answer back, without
sending as Albert. Claude gets its own Teams identity, `claude@popcre.com`
("Claude (AI assistant)", one Teams Essentials licence). Any Claude session on
any of Albert's computers can find a person, message them, and learn of their
reply within about a minute while the session is still open. When two sessions
ask the same person, each reply must reach the session that asked it; if a
reply could belong to more than one question, Claude asks the person which one
they mean instead of guessing.

**If a step conflicts with this goal, the goal wins — stop and flag it.**

## 2. What this application is

- A small Python MCP server (FastMCP 3, Streamable HTTP at `/mcp`), repo
  `https://github.com/u2giants/teams-mcp`, branch `main`.
- Runs once, centrally, on the hetz VPS (178.156.180.212) as a Coolify
  "dockerimage" application, image `ghcr.io/u2giants/teams-mcp`, public URL
  `https://teams-mcp.designflow.app/mcp`. Same pattern as the NAS connector
  (`nas-mcp.designflow.app`, Coolify app `efl17f5iocnz94840pexre9d`).
- Talks to Microsoft Graph with **delegated** permissions as
  `claude@popcre.com` (object id `dd219b13-9a78-467b-bc17-5ca847764975`) in
  tenant `1caeb1c0-a087-4cb9-b046-a5e22404f971`.
- Clients: Claude Code on every machine, wired by the ai-devops dotfiles sync
  (`popcre/ai-devops` `bin/setup-machine.ps1` MCP catalog), token pulled from
  1Password at launch.

## 3. What triggered this work

2026-12-13: Albert wanted two-way Teams with coworkers. A first route (the
claude.ai Microsoft 365 connector, single-user grant to send as Albert — memory
fact `m365-connector-teams-send-grant`) works but speaks as Albert. He decided
Claude needs its own identity, bought the licence, and the coordinator session
created the account. That send-as-Albert grant stays in place; this plan does
not touch it.

## 4. Scope

In: the server, its deploy, the app registration, the one-time sign-in, the
client wiring, live proof with Albert only, undo docs.

NOT in this plan:
- Teams channels/teams (only 1:1 and existing group chats).
- Files, meetings, calls, presence, email.
- Messaging anyone but Albert during proof.
- Removing the send-as-Albert grant.
- Claude Desktop / claude.ai web wiring (Claude Code only; Desktop can be added later).
- Graph change-notification webhooks (see §7).

## 5. Current state

See STATUS and [docs/operations.md](docs/operations.md) for every live id. Gotchas found while building: Coolify ignores `-v` in `custom_docker_run_options` for dockerimage apps (use `POST /applications/{uuid}/storages`); the client launcher's DPAPI secret cache must be deleted after adding a new `op://` reference to `mcp.env`, or the launcher sends an empty bearer (401); `op` CLI hangs unless stdin is `/dev/null`.

## 6. Key findings

- hetz apps with their own domain are Coolify "dockerimage" apps behind
  Coolify's Traefik with Let's Encrypt; DNS is a plain (unproxied) A record in
  Cloudflare zone `designflow.app` → 178.156.180.212 (checked:
  `nas-mcp.designflow.app` resolves to that IP).
- Coolify API is reachable at `https://coolify.designflow.app/api/v1`
  (port 8000 on the IP times out from the office network). Token: 1Password
  `vibe_coding` item "Coolify API Token - Hetz production VPS"
  (`c44ghscsnug2xvvrzzp3on7mme`, field `credential`).
- Cloudflare DNS edit token: 1Password item "cloudflare token"
  (`eclkf24wddwek7qmfxxlwc36he`, field `credential`).
- The tenant has **no Conditional Access policies** (Graph query returned an
  empty list 2026-12-14). Whether security defaults are on could not be read
  (missing `Policy.Read.All` on the Azure CLI token); assume they are, so the
  first interactive sign-in of claude@ may ask to register MFA.
- Remote MCP servers in the dotfiles catalog are launched through
  `mcp-remote-launch.cmd <url> <op://ref>` so the bearer token is resolved from
  1Password at launch and never written to config.

## 7. Approaches rejected

- **Application permissions** (app-only): Graph refuses to send chat messages
  with application permissions (only migration import). Rejected.
- **Username/password (ROPC) token grant**: would put the account password into
  an automated sign-in, breaks under MFA, and the standing rule forbids AI
  password entry. Rejected; one-time device-code sign-in by a human instead.
- **Graph change notifications (webhooks)** for replies: need a public
  validation endpoint, subscription renewal every hour for chat messages, and
  encrypted resource data for message bodies. A 15-second poll of only the
  chats with open questions meets the "about a minute" goal with far fewer
  moving parts. Rejected for v1.
- **Putting the server in `popcre/ai-devops`**: that repo's AGENTS.md says it
  is not a service or container stack and has a heavy merge queue; services
  live in their own repos (devops-mcp, synology-monitor). Only the client
  wiring goes to ai-devops.
- **Cloudflare Tunnel sidecar** (devops-mcp pattern): extra token and tunnel to
  manage; the plain Traefik domain (nas-mcp pattern) is simpler.
- **Blocking MCP tool as the only wait**: blocks the session. A background
  shell command that long-polls and exits on reply wakes the session instead.

## 8. Design decisions (2026-12-14)

Locked:
- Delegated Graph scopes: `Chat.Read`, `ChatMessage.Send`, `Chat.Create`,
  `People.Read`, `User.ReadBasic.All`, `Files.Read`, `Files.Read.All`,
  `offline_access` (plus `openid profile`).
- Public-client app registration "Claude Teams MCP (claude@popcre.com)", no
  client secret. Admin consent is granted **for the claude@ principal only**
  (oauth2PermissionGrant consentType `Principal`), the service principal has
  "assignment required" with only claude@ assigned, and the server refuses any
  signed-in account other than `claude@popcre.com`.
- Refresh token lives in an MSAL cache file on the Coolify persistent volume
  (`/data/msal_cache.json`, mode 600). It is never copied to 1Password (it
  rotates); 1Password records its location.
- Auth to the connector: one bearer token (`MCP_BEARER_TOKEN` env in Coolify),
  stored in 1Password item "Teams MCP connector bearer token (claude@popcre.com, production)".
- Reference tags: every outgoing question is prefixed `[Q-XXXX]` (4 chars,
  base32 without lookalikes). The ask log row records asker (session label),
  chat, Graph message id, recipient, text, time, status.
- Routing order for an incoming message from a person: (1) it replies to/quotes
  a logged message (Teams `messageReference` attachment) → that ask; (2) it
  contains a `[Q-XXXX]` tag → that ask; (3) exactly one open ask to that person
  in that chat → that ask; (4) more than one → not routed; Claude posts one
  clarification listing the open tags; (5) none → stored as unsolicited.
- Wake: `send_message` returns a per-ask wait key and a ready `wake_command`
  (curl loop, ≤ 25 minutes, 50-second long polls against `/wait/<ref>` with
  header `X-Wait-Key`). The session runs it in the background; when the reply
  arrives the command exits and Claude Code re-invokes the session. The MCP
  tool `wait_for_reply` (≤ 50 s) serves in-turn waits.
- Poll: every 15 s for chats with open asks; asks auto-expire (status
  `expired`) after 7 days so nothing is held forever.

Open (implementer's judgment): exact tool descriptions; log retention.

## 9. Steps

1. **Repo + issue** (lead-only: owner-facing). Gate: issue URL in STATUS.
2. **App registration** (lead-only: tenant admin). `az ad app create`
   (public client, `isFallbackPublicClient=true`, required resource access for
   Graph delegated scopes), `az ad sp create`, set
   `appRoleAssignmentRequired=true`, assign claude@ (default role), create
   oauth2PermissionGrant `Principal` for claude@. Gate: `az rest GET
   /oauth2PermissionGrants?$filter=clientId eq '<sp>'` shows one grant with the
   scopes and principalId dd219b13….
3. **Server** (helper-ok after the lead writes `routing.py`; stop-and-ask on any
   Graph permission error). Files: `server.py` (FastMCP tools + Starlette
   routes `/healthz`, `/wait/{ref}`, `/admin/login/*`), `teams_mcp/store.py`
   (SQLite), `teams_mcp/routing.py` (pure routing function), `teams_mcp/graph.py`
   (MSAL + httpx). Gate: `uv run pytest -q` green.
4. **CI** (helper-ok). `.github/workflows/deploy.yml` test → build/push
   `:main` and `:sha-<sha>` → POST Coolify deploy. Gate: run green, Coolify
   deployment finished.
5. **Coolify + DNS** (lead-only: production). Create app via API (dockerimage,
   port 8765, fqdn `https://teams-mcp.designflow.app`, volume `/data`), env
   `MCP_BEARER_TOKEN`, `ALLOWED_UPN`, `TENANT_ID`, `CLIENT_ID`. A record via
   Cloudflare API. Gate: `curl https://teams-mcp.designflow.app/healthz` = 200
   and `/mcp` without token = 401.
6. **Sign-in** (lead-only). `POST /admin/login/start` (bearer) returns a device
   code; a human signs in as claude@ at microsoft.com/devicelogin using the
   1Password item `qqitq5b272hjt7r2nytfgaylgu`. Gate: `account_status` tool
   shows `claude@popcre.com`.
7. **Client wiring** (helper-ok for the catalog edit; stop-and-ask if
   setup-machine structure differs). Add `teams` to the catalog and
   `$ClaudeCodeMcpNames` in `popcre/ai-devops` `bin/setup-machine.ps1`; on
   edge-dev4 add it to `~/.claude.json` the same way. Gate: `claude mcp list`
   shows teams connected.
8. **Proof** (lead-only). From a session: `send_message` to Albert
   (6930f20e-6e91-43a3-909a-1fe21e03d4ce) only; run `wake_command` in the
   background; Albert replies; the background command exits and the session
   is re-invoked with the reply. Gate: transcript + `get_replies` row with
   routing `quoted|tag|single`.
9. **Docs** (lead-only). Undo + design on the issue; memory fact
   `teams-mcp-connector`.

### Adversarial cases (trust boundary: incoming Teams messages, HTTP callers)

| Input | Hostile case | Test |
|---|---|---|
| HTTP `/mcp` | no / wrong bearer | `test_mcp_requires_bearer` |
| HTTP `/wait/{ref}` | wrong or missing wait key, unknown ref | `test_wait_rejects_bad_key` |
| Incoming message | quotes a message that is not one of our asks | `test_route_quote_unknown_falls_through` |
| Incoming message | tag of another person's ask | `test_route_tag_other_recipient_ignored` |
| Incoming message | two open asks, no quote/tag | `test_route_ambiguous_two_open` |
| Incoming message | Claude's own message (echo) | `test_route_ignores_own_messages` |
| Incoming message | HTML/script in body | `test_text_from_html_strips_tags` |
| Sign-in | a different account completes device code | `test_refuses_wrong_upn` |

## 10. Tests

`tests/test_routing.py` (the routing rows above), `tests/test_store.py`
(ask log, expiry), `tests/test_http.py` (bearer, wait key, healthz). Command:
`uv run pytest -q`.

## 11. Constraints and gotchas

- Message no one but Albert until he says otherwise.
- Secrets only in 1Password `vibe_coding`; never in chat, args, logs, commits.
- Never sign out or switch the Azure CLI account on edge-dev4.
- Coolify deploy call must be a POST (a GET returns 405 and curl exits 0).
- Times shown to Albert in EST.
- Rate: Graph chat polling ≤ 1 request per open chat per 15 s.

## 12. Access

Azure CLI on edge-dev4 as Albert@popcre.com (tenant admin). `gh` as
u2giants. SSH `ai@hetz`. 1Password MCP (`op_run`). Coolify and Cloudflare
tokens as in §6. Local run: `uv run python server.py` with `MCP_TEST_MODE=1`.

## 13. Done + risks

Done when every STATUS row is ✅ with evidence. Risks: refresh token expiry
after 90 days idle (the poller refreshes continuously, so only a long outage
lapses it; fix = repeat step 6); Graph throttling; Traefik long-poll timeouts
(wait polls are 50 s to stay under any 60 s proxy limit).
Rollback: Coolify redeploy a previous `sha-` tag. Full undo: issue comment.

## Self-audit

1. Fresh session could execute without asking: yes — goal §1, hosts/ids §2/§6,
   steps with gates §9, secrets by location §6/§8.
2. Background and rejected routes: §3, §6, §7.
3. Goal clear enough for judgment calls: §1 plus locked routing rules §8.

## Lead launch prompt

```
Read plan_teams-mcp.md in u2giants/teams-mcp, STATUS first. Do lead-only rows
yourself. Your helper is your own tool's smaller model — Haiku (high effort)
for Claude Opus, Luna (high) for Sol, GLM Flash for GLM MAX, Mimo Flash for
Mimo Pro. Never a full-strength model. Rules:
https://github.com/popcre/ai-devops/blob/main/templates/system/model-tier-delegation.md
Helpers return finished work or an evidenced blocker, decide nothing, merge or
post nothing, and are taken back after 30 minutes stuck. Verify every gate.
```
