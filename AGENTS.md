# Novus Sync development instructions

## Scope and workflow
- Start with the central Novus Council issue #27 for the current cross-bot task list. Read the relevant module and tests, not the entire repository or historical logs.
- Batch related changes into one branch and pull request. Prefer deterministic regression tests, the existing GitHub Actions checks, and a single verified Railway deployment per batch.
- Do not publish private member evidence, credentials, database contents, or tokens in the public repository. Log only the minimum necessary for operational diagnosis.
- Do not add routine commands or member-facing clutter without a clear need. Preserve the established Novus visual and command patterns.

## Membership and tenure
- After a confirmed genuine departure, tenure is inactive. A verified return within 48 hours inclusive restores only earned prior tenure; any longer absence starts from the latest genuine in-game join. Ambiguous timing holds rank placement for review. Preserve existing historical receipts until independently reconciled. Preserve continuity for confirmed RSN changes and the verified founder account ownership exemption.
- Stable WOM player IDs, complete roster validation, documented departure events, and name-change checks are authoritative. Never treat a transient API error, roster omission, ambiguous rename, or matching name alone as proof of departure or reassignment.
- A confirmed member-wide departure may remove only clan-owned roles. Preserve unrelated roles, Clan Friend access and existing staff protection/review boundaries.
- Novus Points (NP) is the member-facing name; preserve existing CP_* configuration, database keys and receipt identities for compatibility. Do not modify points or create point events to implement tenure-only changes.

## Verification and rollout
- Add regression tests for the exact bug, including stale/partial WOM responses, name-change continuity, idempotence, and linked alt ownership where relevant.
- Before a live data correction, use an integrity-checked persistent SQLite backup and verified evidence; do not erase historical rows.
- Wait for CI success before merging to main. Verify Railway deployment, relevant live log receipts and expected postcondition. Report what was actually verified and any unresolved cases.
