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

    def test_in_game_names_highlighted_idempotently(self):
        from cogs.tasks_cog import remove_exempt_tenure_rows
        guild = Mock()
        embed = discord.Embed(title="Daily Audit")
        embed.add_field(name="In-Game Promotions Due Today (2)", value="- Binaii: Squire → Duellist\n- `its rinn`: Duellist → Inquisitor")
        embed.add_field(name="Member Role Without Tenure (1)", value="- <@299996847194505217> (no active linked RSN)")
        original = embed.fields[0].value
        shown = remove_exempt_tenure_rows(mobile_staff_promotion_embed(embed, guild))
        self.assertEqual(embed.fields[0].value, original)
        self.assertEqual(len(embed.fields), 2)
        self.assertNotEqual(embed.to_dict(), shown.to_dict())
        self.assertEqual(shown.fields[0].value, "- `Binaii`: Squire → Duellist\n- `its rinn`: Duellist → Inquisitor")
        self.assertEqual(len(shown.fields), 1)
        self.assertEqual(mobile_staff_promotion_embed(shown, guild).to_dict(), shown.to_dict())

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
