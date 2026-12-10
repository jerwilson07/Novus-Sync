# Native ticket migration (development draft)
Status: foundation only. Do not merge or deploy until Jeremy reviews the complete working preview. MEE6 remains live. No GEOTW or BOTW/ROTW changes on this branch.

## Panels
- #join-novus (1537889319220551753): membership Apply; leave The Standard and its buttons unchanged.
- #support-hub (1533481323883401216): general dropdown (Report, Help, Suggestion, Feedback, ⚕️ Become Staff); no donation. Separate PvM Diary panel with original rank emojis, /diary, original artwork and green Apply.
- #raid-academy (1558346492144656465): six raid choices with existing custom emojis and separate Raid Elder application panel.
- Both original artwork files supplied by Jeremy in chat; do not regenerate. Asset ingestion and exact custom emoji IDs remain to be wired.
- Panel text and form labels are in native_ticket_policy.py. Preserve existing membership and diary forms.

## Migration constraints
- Existing category IDs and staff role IDs retained. Latest Dec 10 18:17 UTC server config confirms bot roles above moderators, general ticket category private at role level. Export omits member overwrites, topics, messages and threads: live preflight required. Admin roles/bots retain Discord administrator bypass.
- Application and general automation currently expects MEE6 opening messages/topic format; adapt through explicit trusted native ownership and persistent records rather than simulating MEE6. Maintain existing legacy detection and idle reminders.
- Novus Apex owns diary review/rank grants; coordinate a separate Apex integration. Never assume a native topic alone proves ownership.
- Existing /ticket add/remove commands have MEE6-specific checks and exclude applications from their generic eligible category list. Extend safely, not a duplicate command group. /ticket create staff-only.
- One tailored opening message; existing review cards and staff controls retained, no generic duplicate. Staff mentions Council/Moderator/Trial Moderator; Academy notifies Raid Elder. Preserve staff rights and verify category access.
- General support requests free text, staff/Raid Elder/Academy forms modal-based, specialized membership and diary unchanged. Preserve appropriate eligibility and trial pathways. Staff role interest can be captured in application follow-up or optional information.
- Add/remove member dropdowns staff-only; prevent removal of owner, required staff and bots, disclose that invited members can read previous messages. Confirm exact ownership and permissions before mutation.
- Transcript & Delete: staff-only confirmation, freeze or check message history for concurrent writes, archive full transcript with attachments or retained copies to verified private #transcripts (1533185114593427627). Verify actual delivery and identity before deleting. Fail closed on missing evidence, uncertain deliveries or permission failures. Do not delete a ticket solely on a database state.
- Database reservation and archive state primitives are staged, but no Discord adapter registered. Reconciliation for uncertain operations, startup recovery, legacy duplicate checks and cross-bot diary integration required.
- Test privately with fake ticket fixtures and explicit non-public test targets. Validate normal, unauthorized, duplicate, restart, failed archive and permission edge cases. No live panels replaced before review and explicit approval. MEE6 ticketing only retired after end-to-end verification; retain ! commands, reaction roles, static embeds. Existing MEE6 tickets remain until resolved.
