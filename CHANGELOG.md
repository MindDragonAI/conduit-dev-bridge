# Changelog

## 1.1.0 — release fixes

The package retains version 1.1.0 for compatibility with the current manifest and catalog draft.

- Accept callbacks after uncertain webhook delivery. Direct late answers are shared across all direct chats with the same bot and can appear in another direct chat. For each bot, rooms with the same name also share late answers.
- Isolate optional per-bot callback credentials, reserve callback capacity and lock the serving state directory.
- Exclude system messages by default, bound callback history and suppress optional bot-to-bot mentions.
- Title schemas take precedence in Conduit and discussion prompts. Both contexts bypass regex helpers.
- Handle housekeeping, structured titles, unsupported attachments and invalid request bodies locally.
- Add request status logging, configurable retention, permission diagnostics, receiver acceptance checks and private-network setup instructions.
