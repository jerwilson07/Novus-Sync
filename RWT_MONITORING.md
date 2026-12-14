# RWT monitoring

Novus Sync listens to new and edited text messages by human users exclusively in the Community category (1532824279391928563), including public threads and available channel text chats. New channels in the category are covered automatically. No DMs, private threads, staff chat, tickets, other categories, voice audio or general chat archive. Mod-chat is a destination for alerts only. Staff review is restricted to the canonical mod-chat channel and staff roles. Only flagged text is retained. Scores are rules-based, not probabilities. Staff decisions adjust pattern weights by +2 (confirmed) or -4 (false positive), capped at ±12. Inconclusive reviews do not change weights; a moderate base score can never trigger automatic quarantine.

Requires the existing privileged Message Content intent and NOVUS_MESSAGE_CONTENT_ENABLED=true (or existing EXPORT_MESSAGE_CONTENT_ENABLED=true). NOVUS_RWT_ENABLED defaults to true. NOVUS_RWT_QUARANTINE defaults to false: review-only rollout. Enable explicitly after CI and live permissions are verified. The bot must have Manage Messages and Read Message History to quarantine; evidence is sent to private mod-chat first. Attachments and stickers are review-only. A false positive can be reposted by the bot with attribution, not restored as the original user. No member discipline is automatic. SQLite uses the existing persistent data directory. Flagged records and alerts are retained for staff audit until a retention policy is approved.

## Area 51 simulation

Set NOVUS_RWT_AREA51_TEST=true to enable the staff-only test route in channel 1580675660811206837. Each staff message receives a simulated detection result in that channel only. Flagged test messages also produce a clearly labeled simulation alert in mod-chat with a link to the source message. No message deletion, incident records or learning changes occur in test mode. Disable the variable when finished. Production quarantine remains independently gated.

## Staff review controls

Approve Message keeps visible text or attempts an attributed repost if the bot removed it, and records false-positive feedback. Quarantine confirms an already quarantined message or manually deletes the exact reviewed text from its original Community channel before recording confirmed feedback. A changed message, attachment/sticker, missing permission or failed deletion leaves the review open without learning from the attempted action. Inconclusive closes the review without feedback or changing message visibility. Existing button custom IDs remain compatible.
