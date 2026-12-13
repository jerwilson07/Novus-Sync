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
