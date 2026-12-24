# Community submission checklist

**Not submitted.** The repository is MindDragonAI/conduit-dev-bridge and the maintainer is MindDragonAI. The `sha` pin must be filled with the published public commit SHA before submission; the placeholder is unusable. Do not submit this entry as-is, and do not open the catalog pull request without the owner's approval.

| Admission rules | Status and remaining work |
| --- | --- |
| 1, 2, 4, 5 | An owner or major contributor must open a human-reviewed PR after approval. Supply a publicly cloneable HTTPS URL for this repository, maintainer and exact public 40-hex commit. Each future pin needs a new review. |
| 3, 8, 9 | No updater, Desktop surface or Hermes core overrides. The SDK registers local commands only. |
| 6, 7, 10 | Both declarations have empty tools, hooks, middleware and required environment lists. No external Python dependencies. Run the SDK capability probe, install scanner and dependency validation below on the actual pin and review warnings. |
| 11, 12 | Manual plugin replies use the optional `CONDUIT_BRIDGE_REPLY_TOKEN` password declared in `optional_env` through the SDK. No credential-store scraping, approval bypass or interactive waits. Initialization creates bridge-owned service keys. File and arbitrary environment lookup for operational credentials belongs to standalone mode. Review this separation at the pin. |
| 13 | README, SECURITY.md, entry and PR draft disclose network, storage, credentials and process behavior. |
| 14 | Version 1.1.0 and Hermes floor >=1.1.0 match. A real SDK installation is required for admission checks. Legacy 0.23.x deployments should use standalone mode. |
| 15, 16 | Independent bridge. Check for naming or lineage conflicts against the public catalog before submission. |
| 17–20 | Source only. No binary payloads, vault login backend, infringing-content access or token promotion. |
| 21 | Submit only `plugin-catalog/conduit-dev-bridge.yaml` upstream. Use PR-DESCRIPTION.md as the PR body. |

From the proposed public checkout with Hermes 1.1.0 or later, run

```sh
hermes plugins manifest . --check
hermes plugins validate . --require-sdk
hermes plugins validate . --install-deps
```

If declarations drift, regenerate with `hermes plugins manifest .`, inspect the diff and repeat checks before choosing the final pin. SECURITY.md lists the security contact, hello@xenovira.com. Verify the pinned checkout and wait for catalog CI and maintainer review. Offline SDK source checks do not replace these gates.
