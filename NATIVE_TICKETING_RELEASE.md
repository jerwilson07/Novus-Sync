# Native ticket migration (development draft)
Status: pilot Discord adapter implemented; not deployed. Do not merge or deploy until Jeremy reviews the complete working preview. MEE6 remains live. No GEOTW or BOTW/ROTW changes on this branch.

## Panels
- #join-novus (1537889319220551753): membership Apply; leave The Standard and its buttons unchanged.
- #support-hub (1533481323883401216): general dropdown (Report, Help, Suggestion, Feedback, ⚕️ Become Staff); no donation. Separate PvM Diary panel with original rank emojis, /diary, original artwork and green Apply.
- #raid-academy (1558346492144656465): six raid choices in one dropdown with existing custom emojis and separate Raid Elder application panel.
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
- Database reservation and archive state primitives are staged. A disabled-by-default pilot adapter now supports private creation for general and Academy tickets only. Reconciliation for uncertain operations, startup recovery, legacy duplicate checks and cross-bot diary integration required.
- Test privately with fake ticket fixtures and explicit non-public test targets. Validate normal, unauthorized, duplicate, restart, failed archive and permission edge cases. No live panels replaced before review and explicit approval. MEE6 ticketing only retired after end-to-end verification; retain ! commands, reaction roles, static embeds. Existing MEE6 tickets remain until resolved.

## Pilot adapter implementation
- cogs/native_ticket_cog.py: persistent general/Academy select components, reusable panel and intro embeds, request modals, explicit category/role overwrites, fresh channel privacy validation, durable reservation and channel ownership. No automatic panel publication. Requires NATIVE_TICKET_PILOT_ENABLED=true, explicit test user and exact panel message IDs. Existing MEE6 panels unchanged; production activation not authorized.
- General and Academy creation only; membership, PvM Diary and Raid Elder creation remain gated until existing review adapters are wired and tested. No staff pings in pilot. Do not enable in production yet.
- Next: trusted existing application and Elder ownership bridge, Apex diary bridge, staff access controls, attachment-safe transcripts, recovery of uncertain creation, live privacy preflight, original artwork and exact emoji/guide bindings, safe panel cutover. Existing categories and panel channels already recorded; request only missing IDs after verifying current config.
- Approved blue 0x00A8E1 and red 0xFF312D; no footer clutter. Discord native component styles remain Discord-defined. General and Academy are dropdowns. Elder and Academy forms use approved five-question versions.

## Transcript and reopening pilot
- Staff-only confirmation, private destination preflight using existing #transcripts ID, bounded ZIP containing readable text, structured message/embeds and copied attachments with SHA-256. Verify downloaded uploaded bytes, freeze non-administrator writers, compare fresh history and reject threads before deletion. Administrator bypass and residual concurrent-write risk remain; ambiguous failures require manual reconciliation and can leave a ticket frozen. Oversized or unsupported histories are retained, not truncated. Live end-to-end validation required before enabling.
- Archive entry has a staff-only Reopen Ticket control. Only a confirmed deleted native pilot ticket with a recorded archive receipt can be reopened, using a new private channel linked to the original ticket number. Preserve archive, do not restore invited participants automatically, prevent duplicate successor reservations. Prior history remains in staff-only archive. Existing MEE6 transcripts are not retroactively converted.
- Specialized review integration, slash-command compatibility, role/emoji and artwork bindings, pilot target and live permission checks are still required. No production deployment or deletion performed.
