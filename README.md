# conduit-dev-bridge

New here? Follow the step-by-step setup guide: [docs/SETUP.md](docs/SETUP.md)

Use a Grok Bot as an OpenAI-compatible chat model in Hermes Conduit direct chats and Multiplayer rooms. One standalone Python 3.11+ service can route several model IDs to separate webhook routines. The optional Hermes plugin adds local management commands. Loading it starts no service.

```text
Conduit room or direct chat
  ↓  Hermes profile, model ID and API key
Bridge on 127.0.0.1:8765 ─── local title JSON, extractive summary or (pass)
  ├─ SQLite turn store
  ├─ signed POST with message, history and callback URLs ──→ Grok Bot routine
  └─ GET turn / POST reply with reply token ←── HTTPS proxy or private network
  ↓  chat completion or SSE stream
Conduit
```

## Install

Keep a checkout at a stable path. The standalone service uses the Python standard library. From the repository root, run

```sh
mkdir -p "$HOME/.local/bin"
ln -sfn "$PWD/bin/conduit-dev-bridge" "$HOME/.local/bin/conduit-dev-bridge"
export PATH="$HOME/.local/bin:$PATH"
conduit-dev-bridge selftest --json
```

You can also run `bin/conduit-dev-bridge` or `python3 -m conduit_dev_bridge` directly from the checkout.

With the plugin SDK in Hermes **1.1.0 or later**, install the plugin from its public repository. It is not listed in the Hermes community catalog yet.

```sh
hermes plugins install https://github.com/MindDragonAI/conduit-dev-bridge
hermes plugins enable conduit-dev-bridge
hermes conduit-bridge selftest --json
```

Use the standalone launcher for `serve`. Existing systemd installations and older Hermes releases including 0.23.x can keep using the standalone bridge and custom model profile without the SDK.

## Connect a bot

1. **Choose the callback route.** Use a private tailnet reachable by the routine, restricted by tailnet policy. For a public tunnel use the callback-only proxy in [setup](docs/SETUP.md). Set the callback base without a query, fragment or trailing /v1.
2. **Initialize the bridge.** Substitute your reachable callback base. Existing files are preserved, so edit an existing config directly if you change the tunnel.

   ```sh
   cfg="$HOME/.config/conduit-dev-bridge"
   conduit-dev-bridge init --dir "$cfg" --bot dev --display-name Dev \
     --callback-url https://bridge.example.com --json
   conduit-dev-bridge setup-prompt --bot dev --handles dev,build --json
   ```

3. **Configure Grok Bot.** Create a muted webhook routine and paste `routine_prompt`. Follow the numbered `steps`. Bots use the shared reply token by default. To isolate callbacks, generate a token with `keygen --dir DIR --bot NAME`, set that bot's `reply_token_file`, and use the receiver secret named by its generated prompt. For the shared setup, store the effective bridge reply token once in the bot's environment secret `CONDUIT_BRIDGE_REPLY_TOKEN`. Configure a distinct sender signing secret with header `X-CDB-Signature`. Save the same signing secret privately in `$cfg/dev.webhook_secret` with mode 0600. Set `bots.dev.webhook_url` in config.json to the routine's URL. Copy any desired aliases from `example_config`. The helper prints a fresh example and never edits the running config. Use `--template sensitive` for read-only lookups. Require actual signature enforcement in the receiver before processing chat.
4. **Start the service.** Run `conduit-dev-bridge serve` in a separate terminal. Alternatively, with the launcher linked above, install the provided user unit once. Enable lingering for startup at boot without login.

   ```sh
   mkdir -p ~/.config/systemd/user
   install -m 644 systemd/conduit-dev-bridge.service ~/.config/systemd/user/
   systemctl --user daemon-reload
   systemctl --user enable --now conduit-dev-bridge.service
   loginctl enable-linger "$USER"
   conduit-dev-bridge health --json
   conduit-dev-bridge status --json
   ```

5. **Configure Hermes.** Create the profile with `hermes profile create dev`. Put `CDB_API_KEY=<contents of the bridge api_key file>` in that profile's private `.env`. Merge the following `hermes_profile_config` into its `config.yaml`. Keep the dollar sign and braces so Hermes expands the key.

   ```yaml
   model:
     provider: custom
     base_url: http://127.0.0.1:8765/v1
     default: "dev"
     api_key: ${CDB_API_KEY}
   platform_toolsets:
     cli: []
     api_server: []
   no_mcp: true
   ```

   Enable Conduit for `dev` and restart the gateway.

   ```sh
   hermes -p dev plugins enable conduit_push
   hermes gateway restart
   ```

   If the plugin isn't found on a profile created without `--clone`, see [section 7](docs/SETUP.md#7-point-a-hermes-profile-at-the-bridge) for the `config.yaml` fallback. Follow [section 8](docs/SETUP.md#8-pair-and-send-a-direct-message) to pair the profile and send `ping` in a direct chat. After bridge config changes, restart the bridge with `systemctl --user restart conduit-dev-bridge.service` or restart the foreground process.

## Multiplayer and multiple bots

Review [room setup](docs/SETUP.md#9-add-multiplayer-rooms-if-you-want-them) first. On the tested Conduit plugin version (0.339.x), room setup restarted the Hermes gateway and switched room approvals to manual for every bot on the host. Add one profile per bot to the room. Set each profile's default model to its key in `bots`. For example, copy the `dev` object from your own `config.json` to a new `review` key under `bots`, change its display name, handles, webhook URL and signing file to match the second routine, then run `conduit-dev-bridge setup-prompt --bot review`. A single configured bot accepts unknown model names for compatibility. With multiple bots an unknown model gives 404.

Try `@dev ping`. A mention of the room handle, a configured alias, `@all` or `@everyone` in new messages wakes the bot. Required assignments and explicit room-lead routing also wake it. Other group turns, including chatter between peers, return `(pass)` locally. A routine can send `{"pass":true}` to abstain. Summary and compaction helpers return a short extract from the conversation for use as context. Title and follow-up helpers return `(pass)` unless a title JSON schema requests an object. The bridge recognizes schemas named `title` or with `title` as the sole property or sole required property.

## Configuration reference

Path precedence is `--config PATH`, then `CDB_CONFIG`, then `~/.config/conduit-dev-bridge/config.json`. Unknown fields are rejected. Use a separate state directory per running service.

| Field | Meaning |
| --- | --- |
| `listen` | Nonempty list of host:port strings, default `["127.0.0.1:8765"]`. Bracket IPv6. Wildcards are refused. |
| `public_base_url` | HTTP(S) callback base. Empty or omitted uses the first listener. Use a base without credentials, query or fragment for setup. |
| `state_dir` | Required directory for `turns.sqlite3`, default in the example is `~/.local/share/conduit-dev-bridge`. |
| `api_key_file`, `reply_token_file` | Required fallback paths. Keep secrets separate. |
| `api_key_env`, `reply_token_env` | Optional host variable names. Values are trimmed. Nonempty values win over the corresponding file. Supply them to the service itself. |
| `keepalive_s` | SSE comment interval, default 10 seconds. |
| `helper_regexes` | Replacement case-insensitive system prompt patterns. Legacy `helper_patterns` also works. An empty list disables regexes. Title schemas are recognized separately. |
| `bots` | Nonempty object keyed by model ID. Setup accepts IDs matching `[a-z0-9_-]+`. |
| `display_name`, `handles` | Per-bot label and nonempty alias list, defaulting to the model ID and a list containing it. |
| `webhook_url`, `webhook_secret_file` | Per-bot delivery destination and signing file. Missing settings yield a disconnected answer. |
| `timeout_direct_s`, `timeout_group_s`, `history_messages` | Per-bot defaults of 180 seconds, 540 seconds and 30 messages. Zero history sends only the latest message and metadata. |
| `reply_token_env_var` | Per-bot Grok Bot secret name for prompt generation only. Defaults to `CONDUIT_BRIDGE_REPLY_TOKEN` for shared tokens or the corresponding bot-suffixed name for per-bot tokens. |

## CLI reference

Every command accepts `--json`. For commands that read configuration, pass `--config PATH` after the command name. Empty `--config` and `CDB_CONFIG` values count as unset. **Behavior change:** `init` and `keygen` require `--dir` and now reject a nonempty `--config` that earlier versions ignored. Selftest uses its own temporary config. Use `conduit-dev-bridge` or `hermes conduit-bridge` before each command except standalone-only `serve`. Environment variable names match `[A-Z_][A-Z0-9_]*`.

| Command | Result |
| --- | --- |
| `init --dir DIR [--bot ID] [--display-name NAME] [--callback-url URL] --json` | Create the directory (0700), missing keys and config (0600). Lists created paths. Default bot is dev. Custom directories use DIR/state. The default config directory keeps the usual data path. |
| `keygen --dir DIR [--bot NAME] --json` | Create missing shared keys, or the named bot’s reply token with `--bot`. |
| `setup-prompt --bot ID [--display-name NAME] [--callback-url URL] [--reply-token-env NAME] [--signature-header X-CDB-Signature] [--template standard\|sensitive] [--handles h1,h2] --json` | Generate prompt, example, profile, steps and callback warnings. Only the fixed signing header `X-CDB-Signature` is supported. Flags override config defaults. Uses built-in defaults if the default file is absent. A missing file selected by `--config` or `CDB_CONFIG` is an error. |
| `serve --json` | Listen until stopped. Prints startup addresses. |
| `status --json` | Local settings, signing file presence and turn counts. |
| `health --json` | Probe each listener's public GET /healthz. |
| `turns [--limit N] [--bot ID] [--status STATUS] --json` | Recent metadata, default limit 20. |
| `turn TURN_ID --json` | Stored turn including plaintext chat. |
| `reply TURN_ID [--bot NAME] (--text TEXT \| --pass) [--url BASE] [--reply-token-env NAME] --json` | POST a manual reply. Standalone uses the named host variable in place of the configured name, then falls back to the file. |
| `purge --older-than DAYS [--dry-run] --json` | Delete finished turns older than the cutoff, or preview the count. |
| `selftest --json` | Temporary credentials, SQLite and mock webhook over loopback or local pipes. |

For a manual **Hermes plugin** reply, configure the optional plugin secret `CONDUIT_BRIDGE_REPLY_TOKEN` through Hermes. The Hermes plugin reply command can read only the declared secret `CONDUIT_BRIDGE_REPLY_TOKEN`. Use the standalone CLI for per-bot tokens, or store the bot's token under that declared name for a single-bot plugin setup. Use standalone for arbitrary host variable names or file fallback. On `setup-prompt`, the flag names the secret on the **Grok Bot** side and never reads its value.

## Troubleshooting

- “<name> didn't answer in time” (timeout). Check the bot can reach the advertised callback base, the tunnel still points at this listener and the proxy preserves Authorization and strips any prefix. Regenerate the prompt after changing the base. Allow client timeouts longer than the bot timeouts.
- “`Couldn't reach <name> in Grok Bot. Please try again.`” (delivery failure). Check `delivery` in `turns --json` for the delivery result. Refused connections, DNS failures, redirects and HTTP 4xx responses other than 408 or 429 are definitive failures if no earlier attempt had an uncertain outcome. Verify the routine URL and signing settings.
- **401 or rejected delivery.** Use the API key for GET /v1/models and POST /v1/chat/completions, the reply token for turn callbacks and the bot-specific signing secret for the webhook. Check clock skew and raw-body verification.
- **409 on reply.** Identical retries of an accepted answer succeed. Conflicting or expired answers fail. The first late reply is retained. Startup expires old pending turns.
- **Disconnected bot or missing command.** Check `status`, the service user's file permissions and the model ID. Check plugin enablement and the Hermes SDK version. The standalone CLI remains available independently.

## Security disclosure

The CLI reads the selected config and local SQLite data, checks signing files and can create private bridge files. The explicitly started service reads host credentials and sends chat and history to the selected webhook. Health probes bridge listeners. Manual replies send the bearer token and reply to a listener or an operator-supplied URL. Selftest uses temporary local servers. SQLite retains plaintext chat. No telemetry, shell execution, auto-update or automatic service startup. See [SECURITY.md](SECURITY.md) for scopes and transport requirements.

Run `python3 -m unittest discover -q`, optionally `python3 -m pytest -q`, and `bin/conduit-dev-bridge selftest --json` from the checkout.

## Release configuration and operations

| Setting | Default | Effect |
| --- | --- | --- |
| `max_connections`, `max_pending_chats`, `reserved_callback_connections` | 64, 32, 8 | Bound connections across listeners and simultaneous chats, reserving slots for callbacks. Excess requests receive 503. |
| `max_body_bytes`, `max_reply_bytes` | 4194304, 65536 | Cap chat and callback request bodies. |
| `forward_system_messages` | false | System messages are used for routing locally. Enable to store and forward them in webhook history. |
| `wake_on_bot_mentions` | false | Optional mentions from other bots pass locally. Set globally or per bot to enable. |
| `retention_days` | unset | Purge finished turns at startup and hourly. Pending turns are excluded from maintenance. |
| Per-bot `reply_token_file`, `reply_token_env` | unset | Require a distinct credential for that bot's callbacks. Other bots retain shared-token behavior. |

The signed webhook includes latest text, bounded history, bot, turn ID, kind, room metadata, instructions and callback URLs. Turn GET limits both message lists to the bot's history setting. Raw messages returned by GET always exclude system roles. SQLite stores chat in plaintext.

Use `conduit-dev-bridge turn TURN_ID --json` to inspect a late answer. A woken turn for the same bot and room (or direct chat) includes late answers received within 24 hours, once. Direct late answers are shared across all direct chats with the same bot and can appear in another direct chat. For each bot, rooms with the same name also share late answers. Group timeouts and delivery errors pass silently. Unconfirmed delivery permits callbacks until the deadline.

Generate per-bot credentials with `keygen --dir DIR --bot NAME`, configure each file, transfer it to its own routine secret, regenerate prompts and restart. Use standalone `reply TURN_ID --bot NAME --text TEXT` for manual callbacks. Preview retention with `purge --older-than 30 --dry-run --json`, then omit `--dry-run` to delete. Run `conduit-dev-bridge --version` for the package version.
