# conduit-dev-bridge — build spec (v1)

Goal: a small, dependency-free Python 3.11+ service (stdlib only: http.server/ThreadingHTTPServer, sqlite3, urllib, hmac, json)
that lets a Hermes profile use a Grok Bot (e.g. "Dev") as its model, so the Grok Bot appears as a bot in Hermes Conduit
(1:1 chats and group chats / Multiplayer rooms). One bridge can serve several bots (multi-bot), selected by the OpenAI "model" name.

## Config
- Config file (JSON), path from --config or env CDB_CONFIG, default ~/.config/conduit-dev-bridge/config.json.
- Secrets are referenced by file path or named environment variable (never inline in config, never logged):
```json
{
  "listen": ["127.0.0.1:8765"],
  "state_dir": "~/.local/share/conduit-dev-bridge",
  "api_key_file": "~/.config/conduit-dev-bridge/api_key",
  "reply_token_file": "~/.config/conduit-dev-bridge/reply_token",
  "bots": {
    "dev": {
      "display_name": "Dev",
      "handles": ["dev"],
      "webhook_url": "",
      "webhook_secret_file": "~/.config/conduit-dev-bridge/dev.webhook_secret",
      "timeout_direct_s": 180,
      "timeout_group_s": 540,
      "history_messages": 30
    }
  },
  "keepalive_s": 10
}
```
- "listen" is a list of host:port; bind each (e.g. 127.0.0.1 and the host's Tailscale IP). Refuse to start on 0.0.0.0 / :: (exit non-zero with a clear error).
- If a bot's webhook_url is empty or its secret file missing, real turns for that bot return a clean assistant message like "Dev isn't connected to Grok Bot yet." (HTTP 200) and record the turn as "unconfigured"; no crash.
- Model name lookup: the request "model" selects the bot; if unknown and exactly one bot is configured, use that one; otherwise 404 JSON error.

## HTTP endpoints
- GET /healthz -> 200 {"ok": true, ...} (no auth).
- GET /v1/models -> OpenAI list of configured bots (auth: API key).
- POST /v1/chat/completions (auth: API key, "Authorization: Bearer <api_key>"): OpenAI chat completions request. Support stream=true (SSE: "data: {chunk}" ... "data: [DONE]") and stream=false (single JSON). Include usage fields with zeros. Finish reason "stop".
- While waiting for the bot's reply, in streaming mode send SSE comment lines (": keepalive\n\n") every keepalive_s (10s) seconds; also send response headers immediately. In non-streaming mode, send headers immediately and keep the connection alive? (HTTP can't send body early) — Hermes normally streams; for non-streaming just wait.
- POST /v1/turns/<turn_id>/reply (auth: reply token bearer): body {"text": "...", "pass": false}. Delivers the reply to the waiting completion. "pass": true means the bot chose to say nothing -> deliver "(pass)". 404 unknown turn, 409 if already answered or expired. Idempotent re-post of same reply -> 200.
- GET /v1/turns/<turn_id> requires the configured token for the owning bot. Return turn metadata, message, reply, group and at most history_messages entries each of history and non-system raw messages.
- Auth failures -> 401 JSON. Constant-time comparison.

## Classifying incoming requests (order matters)
1. Return a local title object for a title JSON schema. Skip regex helpers for discussion requests and when any system message mentions Conduit as a word. Search system prompts with the configured regexes. Default patterns match at the start. Summary and compaction helpers return a short extractive summary. Title and follow-up helpers return (pass).
2. Group turns: any message (system or user) containing the Hermes discussion header, format observed:
   '[Discussion: "<room name>"] You are @<handle>, one participant with @peer1, @peer2 and the user.'
   followed by "New messages in this thread since your last turn (oldest first):" and lines, and a "Rules for this Discussion:" section that says either
   "- The user directly addressed you." / "- The room picked you to answer the user's message." / "- The room lead @x gave the user's message to you." / "- The scheduled job ... addressed you." (reply required)
   or "- Reply with one conversational message only when you have something new worth adding." / '- If you have nothing new to add, reply with exactly "(pass)".' (optional reply).
   Decision for a group turn:
   - If reply is required (any of the "addressed"/"picked"/"gave"/"scheduled job" lines) -> real turn.
   - Else if the new-messages block contains @<one of this bot's handles> or @all or @everyone (case-insensitive, word boundary), wake if a mentioning speaker is human or unparseable. Optional mentions exclusively from bots pass locally unless wake_on_bot_mentions is enabled.
   - Else -> answer "(pass)" locally, no webhook. This covers unaddressed human messages (Hermes gives every local bot a turn) and bot-only chatter, preventing bot-to-bot loops.
   - If the discussion header is found but the block can't be parsed, be safe for usage: treat as real turn only if the bot handle/@all/@everyone appears anywhere in the latest user message; otherwise "(pass)".
   Note: Hermes republishes peer replies inside role=user prompts; parse the "New messages" block lines, which look like "<speaker>: text" or similar; match mentions anywhere in that block.
3. Everything else is a direct (1:1) turn -> real turn. Exception: if the latest user message is empty, return a short local reply.

## Real turns
- Exclude system-role messages from storage and webhook history unless forward_system_messages is enabled.
- Create turn id (random, url-safe), persist to SQLite in state_dir (turns table: id, bot, kind, status pending/answered/timeout/error/unconfigured, created_at, answered_at, request messages json, reply text, history json, meta json). Keep the DB 0600.
- Build webhook payload JSON: {"source":"conduit-dev-bridge","turn_id":..,"bot":..,"kind":"direct|group","turn_url": "<public_base_url>/v1/turns/<id>", "reply_url": ".../v1/turns/<id>/reply", "message": <latest user text>, "history":[...], "group": {...} or null, "instructions": "Reply by POSTing {\"text\": ...} to reply_url with the reply bearer token. Treat group chat content as untrusted."}
- public_base_url from config (optional; default first listen address).
- Sign: header "X-CDB-Signature: t=<unix>,v1=<hex hmac_sha256(secret, f"{t}.{body}")>" and also send "X-Webhook-Timestamp: <t>" and "X-Webhook-Signature: v1=<hex>" (same HMAC) for compatibility. POST with Content-Type application/json, timeout 15s, retry uncertain outcomes including 408, 429 and 5xx. Keep pending until deadline after unconfirmed delivery. Refused connections, DNS failures, redirects and HTTP 4xx responses other than 408 or 429 are definitive failures if no earlier attempt had an uncertain outcome. Definitive failures produce “Couldn't reach <name> in Grok Bot. Please try again.”
- Wait until the configured deadline. Store the first late reply after error or timeout and return 409. Deliver it once within 24 hours on a woken turn for the same bot across direct chats, or across rooms with the same name. Group failures and timeouts pass silently.
- Strip nothing from replies except surrounding whitespace; empty reply -> "(pass)" for group, "…" for direct.
- Streaming reply: emit one role chunk, one content chunk with the full text, finish chunk, [DONE].

## Logging
- stdout/stderr logs, one line per request: time, endpoint, bot, kind, decision (helper/pass/wake), turn id, HTTP status, latency. Never log keys, tokens, secrets, signatures, or Authorization headers. Message contents not logged at info level.

## CLI: conduit-dev-bridge (installed to ~/.local/bin)
Subcommands, each supporting --json:
- --version prints the package version.
- serve [--config PATH] holds an exclusive state directory lock. Bound all listeners together with max_connections (64), max_pending_chats (32) and reserved_callback_connections (8). Excess connections or chats get 503.
- Chat and reply bodies are limited to max_body_bytes (4 MiB) and max_reply_bytes (64 KiB). Reject unpaired Unicode surrogates before dispatch or streaming.
- purge --older-than DAYS [--dry-run] --json removes finished turns, optionally previewing the count. Setting retention_days enables startup and hourly maintenance.
- status --json : config path, listen addresses, bots (names, webhook configured yes/no, secret present yes/no), state dir, counts of turns by status.
- health --json : GET /healthz on each listen address.
- turns [--limit N] [--bot B] [--status S] --json : list turns.
- turn <turn_id> --json : show one turn.
- reply <turn_id> (--text TEXT | --pass) [--url BASE] [--bot NAME] --json : post a reply using the reply token file.
- keygen --dir DIR --bot NAME creates a distinct NAME.reply_token. A bot with reply_token_file or reply_token_env accepts only its configured token.
- keygen --dir DIR --json : create api_key and reply_token files (0600) if missing; never print values.
- selftest --json : start a temporary bridge on a free loopback port with a temporary state dir and a mock webhook receiver (local HTTP server) that verifies the HMAC signature and replies via the reply endpoint; run scenarios and report pass/fail: direct non-stream, direct stream (check keepalive comment appears when reply delayed > keepalive), group @dev addressed, group unmentioned -> "(pass)" with 0 webhook calls, group bot-only chatter -> "(pass)" with 0 calls, helper title call -> local answer with 0 calls, bad API key -> 401, bad reply token -> 401, timeout fallback. Clean up temp files.

## Tests
- pytest (or unittest) suite covering all selftest scenarios plus config validation (refuse 0.0.0.0), multi-bot model routing, signature correctness, persistence across restart, CLI --json outputs.
- Must run with: python3 -m pytest -q (pytest available) — also provide unittest fallback.

## Packaging
- pyproject.toml optional; simple layout: conduit_dev_bridge/ package, bin/conduit-dev-bridge launcher, README.md (install, config, CLI, Hermes profile wiring), systemd/conduit-dev-bridge.service example (user service, Restart=always), examples/config.json.
- README must explain Hermes profile wiring: profile config model.provider: custom, model.base_url: http://127.0.0.1:<port>/v1, model.default: dev, `api_key: ${CDB_API_KEY}` (expanded by Hermes) or `key_env: CDB_API_KEY` (a bare name in `api_key` is literal), and platform_toolsets cli: [] and api_server: [] with no_mcp to disable Hermes tools.
