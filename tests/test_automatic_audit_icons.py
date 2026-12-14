import unittest
from types import SimpleNamespace
import discord
from cogs.tasks_cog import (
    mobile_staff_promotion_embed, raw_automatic_promotion_line,
    AUTO_TENURE_HEADING, AUTO_CA_HEADING,
)
from novus_logging import check


class Emoji:
    available = True

    def __init__(self, name, emoji_id):
        self.name = name
        self.id = emoji_id

    def __str__(self):
        return f"<:{self.name}:{self.id}>"


class AutomaticAuditIconsTests(unittest.TestCase):
    def test_manual_sync_uses_display_name_and_rank_icons(self):
        from cogs.tasks_cog import manual_tenure_promotion_line
        guild = SimpleNamespace(
            emojis=[Emoji("Squire", 123), Emoji("Duellist", 456)],
            get_member=lambda member_id: SimpleNamespace(display_name="Wise Nut"))
        raw = "- <@123>: `squire` → `duellist`"
        self.assertEqual(manual_tenure_promotion_line(raw, guild),
                         "- `Wise Nut`: <:Squire:123> Squire → <:Duellist:456> Duellist")

    def test_upcoming_date_matches_calendar_countdown(self):
        from datetime import datetime, timezone
        from cogs.tasks_cog import upcoming_promotion_label
        guild = SimpleNamespace(emojis=[])
        member = SimpleNamespace(display_name="Black Guy", id=123, guild=guild)
        entry = dict(member=member, rsn="Black Guy", current_rank="squire",
                     target_rank="duellist", eligible_at=datetime(2026, 12, 15, tzinfo=timezone.utc),
                     days_until=1)
        self.assertIn("December 15, 2026 (1d)", upcoming_promotion_label(entry))
        entry["days_until"] = 0
        self.assertIn("December 15, 2026 (Today)", upcoming_promotion_label(entry))

    def test_both_automatic_sections_are_idempotent_and_reversible(self):
        guild = SimpleNamespace(emojis=[
            Emoji("Duellist", 1533593935136686100),
            Emoji("Inquisitor", 1533593992724353144),
            Emoji("grandmaster", 1537938093041131631),
            Emoji("master", 1537938151161471006),
        ])
        tenure = "- <@123>: `duellist` → `inquisitor`"
        ca = "⚠️ <@456> → **Grandmaster CA** (Discord pending)"
        awarded = f"{check()} <@789> → **Master CA** (awarded)"
        original = discord.Embed(title="Daily Audit")
        original.add_field(name=AUTO_TENURE_HEADING+" (1)", value=tenure, inline=False)
        original.add_field(name=AUTO_CA_HEADING+" (2)", value=ca+"\n"+awarded, inline=False)
        formatted = mobile_staff_promotion_embed(original, guild)
        self.assertIn("<:Duellist:1533593935136686100> Duellist", formatted.fields[0].value)
        self.assertIn("<:Inquisitor:1533593992724353144> Inquisitor", formatted.fields[0].value)
        self.assertIn("🟡 <@456> → <:grandmaster:1537938093041131631>", formatted.fields[1].value)
        self.assertIn(f"{check()} <@789> → <:master:1537938151161471006>", formatted.fields[1].value)
        self.assertEqual(raw_automatic_promotion_line(AUTO_TENURE_HEADING, formatted.fields[0].value), tenure)
        self.assertEqual([raw_automatic_promotion_line(AUTO_CA_HEADING, line) for line in formatted.fields[1].value.splitlines()], [ca, awarded])
        self.assertEqual(mobile_staff_promotion_embed(formatted, guild).to_dict(), formatted.to_dict())
        self.assertEqual(original.fields[0].value, tenure)
        self.assertEqual(original.fields[1].value, ca+"\n"+awarded)
