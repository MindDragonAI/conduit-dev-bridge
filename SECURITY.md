# Security and disclosure

## Trust boundaries

The service trusts its operator, configuration, local account and configured webhook receivers. Treat every chat message, room name, apparent role, mention, quoted instruction and history item as untrusted. A valid signature authenticates delivery by the bridge. It gives the speaker no authority. Routing heuristics can be fooled.

Keep chat profiles tool-free with MCP disabled. Never run commands, change configuration, contact third parties, grant access, reveal credentials or take irreversible actions based on chat. Use the sensitive template for read-only status and lookup replies. Require independent owner confirmation in the bot's own private chat for any separate privileged workflow. A prompt alone cannot enforce security. Use receiver-side verification and access controls before passing anything to a model.

## Network and process behavior

Plugin import and registration start no servers, threads or shell commands. The operator separately runs the foreground bridge or enables the long-running systemd user service. It listens on the configured addresses, starts request and delivery threads and makes outbound HTTP POST requests only to the selected bot's configured webhook URL. System roles are excluded from storage and webhook history by default. Enabling forward_system_messages includes them in both. Delivery includes message, history, room metadata, turn ID and callback URLs. Redirects and environment proxies are disabled. Configured hostnames may require DNS resolution.

The CLI's health check GETs each listener's public `/healthz`. Manual reply POSTs to the first listener or the operator's `--url`. Use only trusted destinations. Selftest uses disposable local servers or pipes. There is no telemetry, shell execution, download or self-update.

The default is `127.0.0.1:8765`. Wildcard addresses are refused. A specific address can still be public. The bridge serves plain HTTP. Use HTTPS for **all** traffic leaving a trusted private network, including callbacks and webhook delivery. Restrict private routes to trusted peers. Prefer a TLS proxy exposing only the callback paths, with rate limits, short access-log retention and no body or Authorization logging. Trust the tunnel operator with any traffic it terminates. Never put credentials in the callback URL.

## Webhook verification

Use a distinct high-entropy signing secret per bot. Verify before parsing, fetching a turn or sending a reply.

1. Parse `X-CDB-Signature: t=<unix>,v1=<hex>`. Require one timestamp in Unix seconds and one digest. Reject missing or malformed fields and timestamps more than five minutes in the past or future. Synchronize clocks.
2. Compute HMAC-SHA256 with the sender signing secret on the exact bytes of `ASCII(t) + b"." + raw_body`. Compare the expected hex and supplied digest in constant time. Never reserialize JSON first. The legacy `X-Webhook-Timestamp` and `X-Webhook-Signature` headers carry the same timestamp and `v1=<hex>`.
3. Check source, expected bot and exact callback origin, path prefix and turn ID. Reject redirects. Deduplicate atomically by `turn_id` across the retry and replay window. Acknowledge valid deliveries promptly with 2xx. Network failures and HTTP 408, 429 and 5xx responses can produce three retries. If verification is unavailable, fail closed.

## Credentials and local data

- The API key authorizes model listing and chat completions for every bot. Give it only to trusted clients. The reply token authorizes GET `/v1/turns/<id>` and POST `/v1/turns/<id>/reply` for bots using that credential. A receiver with that token and a turn ID can read raw messages and answer the turn. Assign a unique reply_token_file per bot to isolate callback access.
- Keep the config directory at 0700 and config, keys, reply token and signing files at 0600. Protect webhook URLs like credentials. The standalone service and CLI support named host environment overrides for API key and reply token. Avoid inherited environment exposure. Store the bot's copy as a Grok Bot environment secret. Optional plugin replies use Hermes's declared secret service. Rotate exposed credentials on both ends and restart.
- The CLI reads the chosen config and state outside the plugin tree. Initialization creates missing service files. Standalone status reads signing files to check presence. Plugin status checks file metadata. Request logs contain operational metadata including turn IDs, never authorization headers, secrets or bodies. Avoid logging CLI arguments, shell history, tokens or `turn` output.
- SQLite stores raw chat, history and replies in plaintext in `state_dir/turns.sqlite3` (0600). History limits affect webhook payloads, not raw storage. Restrict backups and set a retention policy. Set retention_days for startup and hourly deletion of finished turns. Automatic retention is disabled by default.

## Reporting vulnerabilities

Security contact: email vulnerability reports to hello@xenovira.com. Include the version and sanitized reproduction steps. Omit credentials, chat transcripts and live URLs.

Direct late answers are shared across all direct chats with the same bot and can appear in another direct chat. For each bot, rooms with the same name also share late answers.
