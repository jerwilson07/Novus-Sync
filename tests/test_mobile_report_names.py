import unittest
from types import SimpleNamespace
from unittest.mock import Mock
import discord
from cogs.tasks_cog import mobile_staff_promotion_embed
from cogs.council_analytics_cog import monthly_pvm_card


class MobileReportNamesTests(unittest.TestCase):
    def test_staff_copy_preserves_clickable_mentions(self):
        guild = Mock()
        guild.get_member.return_value = SimpleNamespace(display_name="Vecs")
        embed = discord.Embed()
        embed.add_field(name="Automatic Discord CA Promotions (1)",
                        value="<@123456789012345678> → **Master CA** (awarded)")
        shown = mobile_staff_promotion_embed(embed, guild)
        self.assertIn("<@123456789012345678>", shown.fields[0].value)
        self.assertEqual(shown.fields[0].value, embed.fields[0].value)
        self.assertIn("<@123456789012345678>", embed.fields[0].value)

    def test_leaderboard_uses_nickname_and_fallback(self):
        guild = Mock()
        guild.get_member.side_effect = lambda member_id: (
            SimpleNamespace(display_name="Vecs") if member_id == 1 else None)
        card = monthly_pvm_card({"top_raiders": [
            {"member_id": 1, "kc": 20},
            {"member_id": 123456789, "kc": 10}]}, guild=guild)
        self.assertIn("Vecs", card.fields[0].value)
        self.assertIn("Member …456789", card.fields[0].value)
        self.assertNotIn("<@", card.fields[0].value)
