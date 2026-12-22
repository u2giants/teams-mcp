---
summary: Router for the Teams MCP connector repo.
kind: living
status: current
read-when: Any work in this repo
---

# AGENTS.md — teams-mcp

Hosted MCP server that lets Claude sessions use Microsoft Teams as
`claude@popcre.com`. Design, ids, deploy, sign-in and undo: read
[plan_teams-mcp.md](plan_teams-mcp.md) (STATUS first), then
[docs/operations.md](docs/operations.md). Open work: [HANDOFF.d/](HANDOFF.d/).

- Code: `server.py` (tools + HTTP routes), `teams_mcp/routing.py` (pure reply routing),
  `teams_mcp/store.py` (SQLite ask log), `teams_mcp/graph.py` (MSAL + Graph).
- Tests: `uv run pytest -q`. Deploy: merge to `main` → CI builds GHCR image → Coolify POST deploy.
- Never message anyone but Albert without his say-so, and never message staff privately: ask only in the
  shared group chat with that person, Albert and Albert's Claude (owner rule 2026-12-22). Secrets live only in 1Password `vibe_coding`.
