# Novus Sync configuration map

Use these modules for future changes instead of introducing new literal values in cogs.

| File | Responsibility |
| --- | --- |
| novus_channels.py | Pinned guild, channel and category IDs; legacy destinations for migrations only |
| novus_roles.py | Role IDs and rank mappings |
| novus_emojis.py | Custom emoji names, IDs and rendered tokens |
| novus_brand_palette.py | Compiled color defaults |
| novus_live_config.py / sync_branding.json | Validated, revisioned deployment and durable overrides |
| novus_artwork.py | Approved membership and trial art paths and hosted animated art URLs |

Shared values in Raider and Apex are mirrored locally so deployments remain independent. When changing a shared Discord ID, compare all three main branches, update affected registries and run their CI. Live branding overrides take precedence wherever enabled. Do not reset existing revision history or use legacy destinations for new posts. Do not change permissions or rank eligibility as part of a cosmetic refactor.

Approved animated assets are hosted by Novus Apex. Keep their stable filenames and do not introduce duplicate copies. For a future artwork revision, check rendered Discord panels and their existing attachments after deployment.
