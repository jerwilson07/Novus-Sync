import unittest
from types import SimpleNamespace
import discord
from novus_emojis import check, EMOJIS
from novus_brand_palette import CHAMPAGNE

from cogs.tasks_cog import (
    canonical_daily_audit_embed, daily_audit_display_embed,
    is_daily_audit_embed, raw_automatic_promotion_line, AUTO_TENURE_HEADING,
    promotion_rank_label,

)


class DailyAuditLayoutTests(unittest.TestCase):
    def test_mobile_names_and_retry_roundtrip(self):
        guild = SimpleNamespace(
            emojis=[],
            get_member=lambda member_id: SimpleNamespace(display_name="Vecs") if member_id == 123 else None,
        )
        embed = discord.Embed(title="Daily Audit")
        embed.set_footer(text="2026-12-15")
        raw = "- <@123>: "+chr(96)+"squire"+chr(96)+" → "+chr(96)+"duellist"+chr(96)
        embed.add_field(name=AUTO_TENURE_HEADING+" (1)", value=raw, inline=False)
        embed.add_field(name="Linked Members With No Active RSN (1)", value="- <@456789>: no active RSN", inline=False)
        shown = daily_audit_display_embed(embed, guild, "2026-12-15")
        self.assertEqual(shown.title, "NOVUS | Daily Audit")
        self.assertEqual(shown.colour.value, CHAMPAGNE)
        self.assertEqual(shown.fields[0].name, "Discord Promotions (1)")
        self.assertTrue(shown.fields[0].value.startswith(check() + " "))
        self.assertIn("[Vecs](https://discord.com/users/123)", shown.fields[0].value)
        self.assertFalse(shown.fields[0].value.endswith(("\n\u2800", "\n\u200b")))
        self.assertIn("[Member …456789](https://discord.com/users/456789)", shown.fields[1].value)
        self.assertEqual(shown.fields[1].name, "Members Without Active RSNs (1)")
        self.assertEqual(shown.footer.text, "December 15, 2026")
        self.assertTrue(is_daily_audit_embed(shown, "2026-12-15", complete=True))
        self.assertTrue(is_daily_audit_embed(embed, "2026-12-15", complete=True))
        restored = canonical_daily_audit_embed(shown)
        self.assertEqual(restored.fields[0].name, AUTO_TENURE_HEADING+" (1)")
        self.assertEqual(raw_automatic_promotion_line(restored.fields[0].name, restored.fields[0].value), raw)
        self.assertEqual(restored.fields[1].value, embed.fields[1].value)
        self.assertEqual(daily_audit_display_embed(shown, guild, "2026-12-15").to_dict(), shown.to_dict())
        self.assertEqual(embed.fields[0].value, raw)

    def test_name_styles_and_legacy_spacing(self):
        guild = SimpleNamespace(emojis=[], get_member=lambda _: SimpleNamespace(display_name="Iron Bridge | Bobby Wars"))
        embed = discord.Embed(title="Daily Audit")
        embed.add_field(name="Account Updates (1)", value="- <@123>: linked "+chr(96)+"Iron Bridge"+chr(96)+"\n\u200b", inline=False)
        embed.add_field(name="Upcoming In-Game Promotions (1)", value="- "+chr(96)+"Zitty N Zass"+chr(96)+": Duellist → Inquisitor", inline=False)
        shown = daily_audit_display_embed(embed, guild, "2026-12-15")
        self.assertIn("[Iron Bridge | Bobby Wars](https://discord.com/users/123): linked Iron Bridge", shown.fields[0].value)
        self.assertNotIn("\\|", shown.fields[0].value)
        self.assertNotIn(chr(96), shown.fields[0].value)
        self.assertNotIn(chr(96), shown.fields[1].value)
        self.assertFalse(shown.fields[0].value.endswith(("\n\u2800", "\n\u200b")))
        self.assertEqual(shown.fields[1].value, "- Zitty N Zass: Duellist → Inquisitor")
        self.assertEqual(daily_audit_display_embed(shown, guild, "2026-12-15").to_dict(), shown.to_dict())

    def test_ca_and_upcoming_labels_and_legacy_removal(self):
        guild = SimpleNamespace(emojis=[], get_member=lambda _: None)
        embed = discord.Embed(title="Daily Audit")
        embed.set_footer(text="December 16, 2026")
        embed.add_field(name="In-Game Promotions Due Today (1)", value="- MJ4: Duellist → Master Ca", inline=False)
        embed.add_field(name="Upcoming In-Game Promotions (1)", value="- ivyssa: Squire → Duellist on December 17, 2026 (1d)", inline=False)
        embed.add_field(name="Users Removed (1)", value="- `Former Member`", inline=False)
        shown = daily_audit_display_embed(embed, guild, "2026-12-16")
        self.assertEqual(promotion_rank_label(guild, "GrandMaster CA"), EMOJIS["grandmaster"] + " Grandmaster CA")
        self.assertIn(EMOJIS["master"] + " Master CA", shown.fields[0].value)
        self.assertTrue(shown.fields[1].value.endswith("December 17 (Tomorrow)"))
        self.assertEqual(shown.fields[2].value, "- Former Member")
        self.assertEqual(daily_audit_display_embed(shown, guild, "2026-12-16").to_dict(), shown.to_dict())
        self.assertTrue(is_daily_audit_embed(shown, "2026-12-16", complete=True))
        incomplete = discord.Embed(title="Daily Audit (Incomplete)")
        shown_incomplete = daily_audit_display_embed(incomplete, guild, "2026-12-16")
        self.assertFalse(is_daily_audit_embed(shown_incomplete, "2026-12-16", complete=True))
        self.assertTrue(is_daily_audit_embed(shown_incomplete, "2026-12-16"))
