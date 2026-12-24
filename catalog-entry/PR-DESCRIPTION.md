# Add conduit-dev-bridge to the community catalog

This entry lets operators manage a standalone bridge that exposes Grok Bot webhook routines as OpenAI-compatible models in Hermes Conduit. It routes by model ID, handles unaddressed Multiplayer turns locally and accepts authenticated asynchronous replies.

## Hermes surfaces

The manifest v2 Python plugin uses the Hermes 1.1.0 SDK for ten local commands under `hermes conduit-bridge` and an optional `CONDUIT_BRIDGE_REPLY_TOKEN` secret for manual replies. It registers no model tools, hooks, middleware, Desktop UI or provider. The operator configures a custom model profile separately. There are no additional Python dependencies.

## Rule 13 disclosure

- Loading the plugin starts no background work. The operator starts the standalone HTTP bridge explicitly, optionally as a persistent systemd user service. It defaults to loopback and sends signed POSTs containing chat, history, group metadata and callback URLs to the selected configured webhook. Receivers use bearer-authenticated turn and reply endpoints. Remote traffic requires HTTPS outside trusted private networks.
- Local commands read the selected bridge config and SQLite state outside the plugin directory. Status checks signing file metadata. Turn inspection prints plaintext chat. Initialization and key generation write missing private files. SQLite retains raw chat and replies in plaintext. The standalone service reads private API key, reply token and per-bot signing files, with optional host environment overrides for the first two. Each routine receives its own configured reply token or the shared fallback. Purge can delete finished turns, manually or on configured retention.
- Health probes configured listeners. Manual reply sends a bearer-authenticated POST to the bridge or a user-specified base. The plugin obtains its token via Hermes. Selftest runs temporary local servers with disposable credentials. Setup prints instructions and never contacts Grok Bot.
- No shell commands, automatic service installation, self-update, usage reporting or telemetry. See SECURITY.md in the pinned repository for the verification and replay policy.
