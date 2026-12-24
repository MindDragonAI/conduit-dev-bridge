# Connect a Grok Bot to Hermes Conduit

## 1. Check what you need

Start with one bot and a direct chat. This guide calls both the bot's model ID and its Hermes profile `dev`. Run the shell commands on the Hermes host, from the root of a stable checkout, as the user who will run the bridge.

1. Conduit sends your message through a Hermes profile. Hermes calls the bridge as an OpenAI-compatible chat model.
2. The bridge looks up the model ID, saves a turn in SQLite and sends a signed request to that bot's webhook routine.
3. The routine calls back with an answer. The bridge returns it to Hermes and you see it in Conduit. Some housekeeping requests and unaddressed room messages are handled locally.

Have these ready before you start.

- Python 3.11 or newer as `python3`. The bridge uses the standard library. The signing secret example also uses OpenSSL.
- Hermes with the Conduit plugin and the Conduit app you already use. The optional bridge plugin needs the plugin SDK and Hermes `>=1.1.0` as specified in [plugin.yaml](../plugin.yaml). Older versions such as 0.23.x can use the standalone CLI and a custom model profile.
- Owner access to a Grok Bot that can create a webhook-triggered routine, verify signed deliveries, store secrets and make HTTP callbacks.
- Git, to clone this repository from https://github.com/MindDragonAI/conduit-dev-bridge. Replace example domains throughout.

## 2. Install the standalone launcher

Keep this checkout in place. The launcher follows the symlink back to the Python package.

```sh
python3 --version
mkdir -p "$HOME/.local/bin"
ln -sfn "$PWD/bin/conduit-dev-bridge" "$HOME/.local/bin/conduit-dev-bridge"
export PATH="$HOME/.local/bin:$PATH"
conduit-dev-bridge selftest --json
```

Look for `"ok": true`. Selftest creates temporary credentials and a mock bot. It doesn't need your real bot. Keep the PATH line in your shell startup file if new terminals can't find the command.

**Optional Hermes commands.** If your Hermes has the SDK, run:

```sh
hermes plugins install https://github.com/MindDragonAI/conduit-dev-bridge
hermes plugins enable conduit-dev-bridge
hermes conduit-bridge selftest --json
```

The plugin only adds management commands such as `hermes conduit-bridge status --json`. It never starts the service. Always use the standalone launcher for `serve`.

## 3. Pick one way for the routine to reach the bridge

There are two URLs to keep straight. **The callback base** points back to your bridge and goes in `public_base_url`. **The webhook URL** points to Grok Bot and comes from step 5. The bot's execution environment must be able to reach the callback base, even when your phone is offline.

Choose one route below. The bridge listens on plain HTTP at `127.0.0.1:8765` by default. A proxy may report an unavailable upstream until you start the service in step 6.

- **Same host.** Use `http://127.0.0.1:8765` only if the routine can access that same loopback interface. A hosted bot can't reach your machine this way.
- **Trusted tailnet.** If the routine can reach your tailnet, run the following on the bridge host.

  ```sh
  tailscale serve --bg http://127.0.0.1:8765
  ```

  Use the HTTPS URL it reports, typically `https://<machine>.<tailnet>.ts.net`. Alternatively, after initialization add the host's actual tailnet IP to `listen`, for example `"listen": ["127.0.0.1:8765", "100.64.0.x:8765"]`. Replace `x` before saving. Use `http://100.64.0.x:8765` with that same substitution as the callback base. Restrict access to trusted peers. Keep loopback for Hermes.

Restrict Tailscale access with tailnet policy. A private route from the routine is the expected deployment.

### Optional: public tunnel (not recommended)

Run a callback-only reverse proxy first. This Caddyfile binds the proxy to loopback, limits request bodies and forwards only callback paths.

```caddyfile
http://127.0.0.1:8766 {
    handle /v1/turns/* {
        request_body {
            max_size 64KiB
        }
        reverse_proxy 127.0.0.1:8765
    }
    handle {
        respond 404
    }
}
```

Point Cloudflare quick tunnel (`cloudflared tunnel --url http://127.0.0.1:8766`) or ngrok (`ngrok http 127.0.0.1:8766`) at the proxy. Use its HTTPS origin. From the remote execution environment, run these checks without credentials:

```sh
curl -s -o /dev/null -w '%{http_code}\n' "$CALLBACK_BASE/v1/turns/turn_test"         # 401
curl -s -o /dev/null -w '%{http_code}\n' "$CALLBACK_BASE/v1/chat/completions"     # 404
```

Use a base like `https://bridge.example.com` without `/v1`, credentials, query or fragment. The bridge appends `/v1/turns/<turn_id>` and `/reply`. A prefix like `/cdb` works only if your proxy strips it before forwarding.

## 4. Initialize the files and generate instructions

Replace the example callback base with your choice. Keep using the same shell so `$cfg` stays set. These steps assume the default directory and no `CDB_CONFIG` override.

```sh
cfg="$HOME/.config/conduit-dev-bridge"
conduit-dev-bridge init --dir "$cfg" --bot dev --display-name Dev \
  --callback-url https://bridge.example.com --json
conduit-dev-bridge setup-prompt --bot dev --json
```

`init` lists the paths it created. It creates a private directory and missing `api_key`, `reply_token` and `config.json` files. **It never overwrites an existing config.json**, even if you supply different flags. Edit that file directly and rerun `setup-prompt` if needed. If you chose direct tailnet access, update `listen` now.

For keys alone, the following creates only missing key files. After a successful init, expect an empty `created` list.

```sh
conduit-dev-bridge keygen --dir "$cfg" --json
```

Both commands that create files use `--dir` and reject `--config`. For another directory, pass `--config "$cfg/config.json"` after each config-reading command or set `CDB_CONFIG` to that file. Adjust the service unit too. An explicit missing file is an error. With neither override and no default file, `setup-prompt` can still preview built-in defaults.

Read these five fields from the JSON result of `setup-prompt`.

| Field | What to do with it |
| --- | --- |
| `routine_prompt` | Copy the instructions into Grok Bot. |
| `example_config` | Compare this fresh single-bot example with your file. It omits your real webhook URL. The helper doesn't edit your files. |
| `hermes_profile_config` | Save this YAML for step 7. Adjust the local address if you changed the listener. |
| `steps` | Follow the checklist for this bot. |
| `warnings` | Check for loopback or plain HTTP warnings. An empty list doesn't prove reachability. |

For easy copying, omit `--json`. The first section is the prompt, followed by example JSON, YAML and steps. For a bot that must give only read-only status or lookup answers, use the second command instead and restrict its permissions accordingly.

```sh
conduit-dev-bridge setup-prompt --bot dev
conduit-dev-bridge setup-prompt --bot dev --template sensitive
```

## 5. Set up the Grok Bot routine

As the owner, open a private chat with your Grok Bot and make the requests below in order. Keep secrets out of chat messages, group rooms, screenshots and Git. Use a private secret-entry or transfer route that your Grok Bot offers for secret values; if you aren't sure which route that is, ask the bot before sending any secret. The requests below name the secrets without including them.

1. Ask the bot, “Create a webhook-triggered routine for Dev. Keep it muted so it never posts in your own chat. Use the following instructions for the routine and return its webhook URL privately.” Paste only the text of `routine_prompt`. Keep the returned URL private.
2. Bots use the shared reply token by default. To isolate callbacks, generate a token with `keygen --dir DIR --bot NAME`, set that bot's `reply_token_file`, and use the receiver secret named by its generated prompt. For the default setup, ask it to save the contents of `$cfg/reply_token` as an environment secret named `CONDUIT_BRIDGE_REPLY_TOKEN` available to the routine. Supply the value privately. The file named `api_key` is for Hermes.
3. Create the sender signing secret. For a new bot, generate it on the bridge host first; the subshell refuses to overwrite an existing file.

   ```sh
   ( umask 077; set -o noclobber; openssl rand -hex 32 > "$cfg/dev.webhook_secret" )
   chmod 600 "$cfg/dev.webhook_secret"
   ```

   Then ask the bot to store this value as the routine's sender signing secret with signature header `X-CDB-Signature`, and transfer it through the private route from the start of this section. The bridge strips surrounding whitespace. Both the bridge and the routine must use the remaining secret text exactly as stored. Use the hex text as-is. Do not hex-decode it. If the routine supplies the secret instead, save that value in `$cfg/dev.webhook_secret` by running `( umask 077; cat > "$cfg/dev.webhook_secret" )`, pasting the value and pressing Ctrl+D, so it doesn't enter shell history; then run `chmod 600 "$cfg/dev.webhook_secret"`. For another bot the filename is `<bot>.webhook_secret`.
4. Confirm the receiver verifies the signature **before** processing chat. It must check `t=<unix>,v1=<hex>` using HMAC-SHA256 over the timestamp, a dot and the exact raw body bytes. The legacy headers `X-Webhook-Timestamp: <unix>` and `X-Webhook-Signature: v1=<hex>` carry the same timestamp and signature. Reject bad signatures and timestamps more than five minutes off. Check the expected bot and callback destination, deduplicate by `turn_id` and acknowledge valid deliveries promptly with HTTP 2xx. If verification is unavailable, stop before sending real messages. A prompt alone cannot enforce this.
5. Edit `$cfg/config.json` privately. Set `webhook_url` inside `bots` → `dev` to the routine URL. Check that the top-level `public_base_url` matches section 3 and `bots.dev.webhook_secret_file` points to the signing file. Keep the existing paths and other settings. If you use environment overrides on the bridge, distribute the effective credentials as described in the [configuration reference](../README.md#configuration-reference).
6. After these steps, confirm the routine exists, is muted, holds the `CONDUIT_BRIDGE_REPLY_TOKEN` secret and verifies `X-CDB-Signature`, and that `config.json` has the routine URL. Section 6 then checks the running bridge.

**What the routine receives.** Each signed JSON delivery contains `source` (`conduit-dev-bridge`), a unique `turn_id`, `bot` (the model ID), `kind` (`direct` or `group`), `turn_url`, `reply_url`, `message` (latest user text), `history` (up to 30 recent messages by default), `group` (room, handle and reason for waking, or null) and `instructions`.

The routine sends a JSON POST to `reply_url` with `Authorization: Bearer <reply token>` and body `{"text":"answer"}` or `{"pass":true}`. It can GET `turn_url` with the same header if needed. Never follow redirects. The initial webhook acknowledgment only confirms delivery. Hermes waits for the separate reply.

## 6. Start the bridge and check it

Choose one way to run the service. On Linux with systemd, the [user unit](../systemd/conduit-dev-bridge.service) uses the symlink from step 2 and the default config path. From the checkout run

```sh
mkdir -p "$HOME/.config/systemd/user"
install -m 644 systemd/conduit-dev-bridge.service "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
systemctl --user enable --now conduit-dev-bridge.service
loginctl enable-linger "$USER"
```

Enabling the unit starts it now and on future user manager starts. Lingering starts the user manager at boot without a login. You may need an administrator to enable it. In a user unit, ordering after `network-online.target` has no effect on when the system network comes online. If `listen` includes a tailnet IP, `Restart=always` with `RestartSec=5` retries every 5 seconds until that address exists. Arrange separate startup for any tunnel you depend on.

For a foreground run, including on macOS, leave this running in its own terminal. Stop it with Ctrl+C. On macOS you can also configure your own launch agent to run the same launcher and arguments.

```sh
conduit-dev-bridge serve
```

In another terminal with the launcher on PATH, run

```sh
conduit-dev-bridge health --json
conduit-dev-bridge status --json
```

Expect `ok` true for each listener. Check that `bots.dev.webhook_configured` and `secret_present` are true. Health checks local listener URLs, while status reads local settings and SQLite even if the service is down. Neither proves the routine can reply.

From another device that can reach the callback base, run the following check using your own base URL. Do this off the bridge host.

```sh
curl https://bridge.example.com/healthz
```

Expect `{"ok":true}`. If your proxy forwards only `/v1/turns/`, it blocks this check. Test from a trusted device with a route to `/healthz`.

After config changes restart the foreground process or run

```sh
systemctl --user restart conduit-dev-bridge.service
```

Wait for active chats to finish first. Restarting expires pending turns.

## 7. Point a Hermes profile at the bridge

1. Create a dedicated profile. Replace `dev` with your chosen profile name if needed.

   ```sh
   hermes profile create dev
   ```

2. A named profile keeps `config.yaml` and `.env` in `~/.hermes/profiles/<name>/`. The default profile keeps both files in `~/.hermes/`. In the new profile's private `.env`, add a line in the form `CDB_API_KEY=<contents of api_key file>`. Replace the entire placeholder with the single line from `$cfg/api_key`. Keep the file private (0600).
3. Merge `hermes_profile_config` into that profile's `config.yaml`. Update existing keys in place to avoid duplicate YAML sections. For the default listener it looks like this.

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

   Here `base_url` **includes** `/v1`. The model default matches the key under `bots`. The empty lists disable Hermes tools on both platforms and `no_mcp` disables MCP. If Conduit chats run on their own platform name, also set `platform_toolsets.<that platform>: []` so tools stay off there.
4. Keep the dollar sign and braces. Hermes expands only `${VAR}` or `${env:VAR}` references in YAML. **`api_key: CDB_API_KEY` sends the literal string and causes HTTP 401.** Alternatively, replace the entire `api_key` line with `key_env: CDB_API_KEY` at the same indentation. That setting takes a variable name.
5. Enable Conduit. `-p dev` targets the named profile. Replace `dev` with your chosen profile name here and in section 8.

   ```sh
   hermes -p dev plugins enable conduit_push
   ```

   Step 1 created the profile without `--clone`, so `plugins enable` may not find `conduit_push`. If it reports that, add `conduit_push` to `plugins.enabled` in that profile's `config.yaml`. Update existing keys in place and keep other enabled plugins. Remove `conduit_push` from `plugins.disabled` if present.

   ```yaml
   plugins:
     enabled: [conduit_push]
   ```

   Restart the gateway.

   ```sh
   hermes gateway restart
   ```

## 8. Pair and send a direct message

1. Choose one way to pair the profile.

   - **Pairing code.** In Hermes Conduit, open **Settings > Notifications**, enable notifications and create a pairing code. Keep it private. Don't paste it into group rooms or Git. Each code expires after ten minutes and can be claimed only once. Replace `XXXXX-XXXXX` with the code and claim it from the matching profile.

     ```sh
     hermes -p dev conduit-push pair XXXXX-XXXXX
     ```

   - **Automatic pairing.** With Conduit plugin 0.24+, switch to the profile in Conduit. The plugin can pair the active dashboard's profile automatically. If the status check in step 2 doesn't show it paired, use a pairing code.

2. Check the pairing status for the same profile.

   ```sh
   hermes -p dev conduit-push status
   ```

3. Open a direct chat with the profile and send **ping**. Check for an answer in Conduit, then run

   ```sh
   conduit-dev-bridge turns --json
   ```

   Find the newest entry with `bot` equal to `dev` and `kind` equal to `direct`. It may start as `pending`. Look for `answered` and a 2xx `delivery` value. On systemd, compare its `id` with `turn_id` in the journal.

   ```sh
   journalctl --user -u conduit-dev-bridge
   ```

   Look for the chat request with decision `wake` and the callback endpoint `/v1/turns/:id/reply`. The journal shows routing, HTTP status and timing. Read the actual webhook HTTP result or `network error` for a definitive connection failure. An uncertain network outcome appears as `unconfirmed: network error` in the `delivery` field of `turns`. Foreground runs print request metadata to the terminal.

## 9. Add Multiplayer rooms if you want them

**This affects every bot on the host.** When this was set up on a working Conduit install (Conduit plugin 0.339.x), `rooms setup` enabled the Hermes API server on port 8642, restarted the Hermes gateway and switched room approvals to manual for every bot on the host. Plan for the restart and review who can reach that port before running setup.

1. Set up rooms on the host.

   ```sh
   hermes conduit-push rooms setup
   ```

2. In Conduit, link the hosts under **Settings > Multiplayer > Links**. You can also use the CLI commands `hermes conduit-push links invite`, `hermes conduit-push links list` and `hermes conduit-push links accept`.

3. Invite the bot by its `@handle` into a group room and handle the approval manually. Try `@dev ping` using its actual handle.

The bridge looks for the room handle, a configured alias, `@all` or `@everyone` in new messages. Required assignments from the room, lead or a scheduled job and explicit room-lead routing can also wake it. Optional mentions exclusively from bot speakers pass locally unless wake_on_bot_mentions is enabled. Other group turns return `(pass)` locally without a webhook or stored turn. An addressed routine can also abstain.

## 10. Add a second bot

Generate a distinct token for each routine, including existing bots. For example, run
`conduit-dev-bridge keygen --dir "$cfg" --bot review`, set the review bot's
`reply_token_file` to the full path of `review.reply_token`, and transfer its contents
to that routine's secret `CONDUIT_BRIDGE_REPLY_TOKEN_REVIEW`. Repeat for dev before
restarting. Regenerate each prompt. The standalone `reply --bot NAME` selects its
credential. Keep the legacy shared token only when routines sharing it are equally trusted.

1. In `config.json`, copy the entire `dev` object under a second key, `review`, inside `bots`. Keep `dev`. Change the copy's `display_name` to `Review`, `handles` to `["review"]`, and the signing filename to `review.webhook_secret` in the same directory. Copying the object also copies any `reply_token_file`. Give the new bot its own token file when using per-bot credentials. Clear the copied `webhook_url` until the new routine is ready.
2. Generate instructions for that key.

   ```sh
   conduit-dev-bridge setup-prompt --bot review --json
   ```

3. Repeat step 5 for the second bot with its own signing secret and webhook URL. Save the new URL in `bots.review.webhook_url`. Use the per-bot routine secret named in the generated prompt. Restart the bridge and check both entries in status.
4. Repeat sections 7 and 8 with a second profile created using `hermes profile create review`, using `-p review` in place of `-p dev`. Set `model.default` to `review`. Pair and test it separately before inviting it into rooms.

With one bot the bridge routes even an unknown model to that bot. With multiple bots an unknown model returns HTTP 404. Check the first profile's model ID too.

## 11. Troubleshoot and protect your data

| Symptom | What to check |
| --- | --- |
| “`Couldn't reach <name> in Grok Bot. Please try again.`” (delivery failure) | Check `delivery` in `turns --json` for the delivery result. Refused connections, DNS failures, redirects and HTTP 4xx responses other than 408 or 429 are definitive failures if no earlier attempt had an uncertain outcome. Verify the routine URL, signature, raw bytes and clocks. |
| “<name> didn't answer in time” (timeout) | If `delivery` shows 2xx, check callback reachability from the routine, the proxy path, Authorization forwarding and the routine's POST. Allow client timeouts longer than 180 seconds for direct chat and 540 seconds for groups with default settings. |
| State directory locked or address in use | Stop the competing service or select independent state and listener settings. |
| Missing credential or invalid config | Check file access as the service user, JSON line number, callback base and token uniqueness. |
| HTTP 401 | For models or chat, check the profile's `.env`, the literal-key mistake in step 7 and the gateway restart. For turn GET or reply POST, check the reply token. A 401 in `delivery` comes from the webhook receiver. |
| HTTP 409 on reply | A conflicting answer or a turn that can no longer accept replies returns 409. Repeating an accepted answer with the same text succeeds. The first late answer after timeout is stored but doesn't reopen the chat. Send a fresh message. |
| “Dev isn't connected to Grok Bot yet.” | Check for `unconfigured`, a blank webhook URL or a missing, empty or unreadable signing file. Confirm the service user and config path, then restart after edits. |
| `(pass)` | Mention the room handle explicitly or check the bot's `handles` list. A local pass has no turn entry. A routine can also return a pass. |
| `plugins enable` can't find `conduit_push` | If the profile was created without `--clone`, update its `config.yaml` and restart the gateway as shown in section 7, step 5. |
| Pairing code expired or already used | Create a new code under **Settings > Notifications** and claim it once from the matching profile within ten minutes. |
| Missing command | Check the symlink and PATH from step 2. For `hermes conduit-bridge`, check SDK support and plugin enablement. Use standalone for `serve`. Rooms setup belongs to the Conduit plugin. |
| Tunnel URL changed | Edit `public_base_url`, regenerate the prompt for each bot, update the routine instructions and allowed callback origin, then restart the bridge. Rerunning init won't update the file. |
| Service only starts after login | Check that the unit is enabled for the correct user and lingering was allowed. Review the journal for a missing launcher, config or credentials. Check the tunnel also starts at boot. |

**Security checklist.** Keep the config directory at 0700 and config, secrets and keys at 0600. Never commit secrets or webhook URLs. Treat chat and history as untrusted. Keep tools disabled and verify signatures outside the model. The API key covers all bots. A per-bot reply token covers only that bot. Use separate instances and credentials across trust boundaries. SQLite retains raw chat and replies in plaintext even if you reduce webhook history. Automatic purge is disabled by default. Set retention_days for startup and hourly removal of finished turns, or preview manual removal with `purge --older-than 30 --dry-run --json`. Restrict access and backups, and plan retention. Read [SECURITY.md](../SECURITY.md) before exposing the bridge.

## Receiver acceptance test

Use a disposable routine, signing key and authenticated callback recorder on the allowed private origin. Configure the recorder to accept synthetic turn IDs and log only turn ID, method and count. From this checkout run:

```sh
python3 scripts/receiver-check.py --webhook "$TEST_WEBHOOK" --secret-file "$TEST_SECRET_FILE" --callback-base "$TEST_CALLBACK_BASE" --bot dev
```

Match JSON turn IDs against receiver and recorder logs. Expect the valid delivery to receive 2xx and produce one reply. Its duplicate should be acknowledged with no additional processing or reply. Expect rejection for the incorrect signature and the timestamp ten minutes in the past, with zero callbacks for either ID. HTTP responses alone cannot confirm deduplication.

System-role messages are excluded from storage and webhook history unless `forward_system_messages` is enabled. Read a stored late answer with `conduit-dev-bridge turn TURN_ID --json`. A woken turn can collect it once within 24 hours for the same bot and room name or for a direct turn with the same bot. Direct late answers are shared across all direct chats with the same bot and can appear in another direct chat. For each bot, rooms with the same name also share late answers.

The Hermes plugin reply command can read only the declared secret `CONDUIT_BRIDGE_REPLY_TOKEN`. Use the standalone CLI for per-bot tokens, or store the bot's token under that declared name for a single-bot plugin setup.

## Upgrading

Stop the bridge service, update the checkout, then start the service. After upgrade, the default reply size limit is 64 KiB. System messages are excluded from webhook history by default, peer-bot mentions no longer wake the bot by default, and group delivery failures and timeouts return a silent `(pass)`.
