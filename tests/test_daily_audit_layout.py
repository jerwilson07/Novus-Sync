import unittest
import datetime
from types import SimpleNamespace
import discord
from novus_emojis import check, EMOJIS
from novus_brand_palette import CHAMPAGNE

from cogs.tasks_cog import (
    canonical_daily_audit_embed, daily_audit_display_embed,
    is_daily_audit_embed, raw_automatic_promotion_line, AUTO_TENURE_HEADING,
    promotion_rank_label, promotion_entry_label, upcoming_promotion_label, daily_profile_link, manual_audit_embeds,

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
        self.assertTrue(shown.fields[0].value.endswith("\n\u2800"))
        self.assertFalse(shown.fields[-1].value.endswith(("\n\u2800", "\n\u200b")))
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
        self.assertTrue(shown.fields[0].value.endswith("\n\u2800"))
        self.assertFalse(shown.fields[-1].value.endswith(("\n\u2800", "\n\u200b")))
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
        self.assertTrue(shown.fields[1].value.endswith("in 1d\n\u2800"))
        self.assertEqual(shown.fields[2].value, "- Former Member")
        self.assertEqual(daily_audit_display_embed(shown, guild, "2026-12-16").to_dict(), shown.to_dict())
        self.assertTrue(is_daily_audit_embed(shown, "2026-12-16", complete=True))
        incomplete = discord.Embed(title="Daily Audit (Incomplete)")
        shown_incomplete = daily_audit_display_embed(incomplete, guild, "2026-12-16")
        self.assertFalse(is_daily_audit_embed(shown_incomplete, "2026-12-16", complete=True))
        self.assertTrue(is_daily_audit_embed(shown_incomplete, "2026-12-16"))

    def test_clickable_in_game_names_and_departed_members(self):
        mj = SimpleNamespace(id=123, display_name="MJ4")
        ivy = SimpleNamespace(id=456, display_name="ivyssa")
        guild = SimpleNamespace(emojis=[], members=[mj, ivy], get_member=lambda _: None)
        mj.guild = guild
        embed = discord.Embed(title="Daily Audit")
        embed.add_field(name="In-Game Promotions Due Today (1)", value="- MJ4: Duellist → Master Ca", inline=False)
        embed.add_field(name="Upcoming In-Game Promotions (1)", value="- ivyssa: Squire → Duellist on December 17, 2026 (1d)", inline=False)
        embed.add_field(name="Users Removed (1)", value="- " + daily_profile_link(789, "Former RSN"), inline=False)
        shown = daily_audit_display_embed(embed, guild, "2026-12-16")
        self.assertIn("[MJ4](https://discord.com/users/123)", shown.fields[0].value)
        self.assertIn("[ivyssa](https://discord.com/users/456)", shown.fields[1].value)
        self.assertIn("[Former RSN](https://discord.com/users/789)", shown.fields[2].value)
        self.assertEqual(daily_audit_display_embed(shown, guild, "2026-12-16").to_dict(), shown.to_dict())
        entry = dict(member=mj, rsn="Alt RSN", current_rank="squire", target_rank="duellist",
                     eligible_at=datetime.datetime(2026, 12, 17), days_until=1)
        row = upcoming_promotion_label(entry, clickable=True)
        self.assertIn("[MJ4 (Alt RSN)](https://discord.com/users/123)", row)
        fresh = discord.Embed(title="Daily Audit")
        fresh.add_field(name="Upcoming In-Game Promotions (1)", value=row, inline=False)
        rendered = daily_audit_display_embed(fresh, guild, "2026-12-16")
        self.assertIn("[MJ4 (Alt RSN)](https://discord.com/users/123)", rendered.fields[0].value)
        self.assertEqual(daily_audit_display_embed(rendered, guild, "2026-12-16").to_dict(), rendered.to_dict())
        guild.members.append(SimpleNamespace(id=999, display_name="MJ4"))
        ambiguous = daily_audit_display_embed(embed, guild, "2026-12-16")
        self.assertNotIn("https://discord.com/users/", ambiguous.fields[0].value)

    def test_short_countdown_migrates_both_date_formats(self):
        guild = SimpleNamespace(emojis=[], get_member=lambda _: None)
        embed = discord.Embed(title="Daily Audit")
        embed.add_field(name="Upcoming In-Game Promotions (3)", value=(
            "- A: Squire → Duellist on December 17 (Tomorrow)\n"
            "- B: Squire → Duellist on December 18, 2026 (2d)\n"
            "- C: Squire → Duellist in 3d"), inline=False)
        shown = daily_audit_display_embed(embed, guild, "2026-12-16")
        self.assertEqual(shown.fields[0].value, (
            "- A: Squire → Duellist in 1d\n"
            "- B: Squire → Duellist in 2d\n"
            "- C: Squire → Duellist in 3d"))
        self.assertEqual(daily_audit_display_embed(shown, guild, "2026-12-16").to_dict(), shown.to_dict())



class ManualAuditLayoutTests(unittest.TestCase):
    def test_manual_reports_match_daily_audit_and_link_names(self):
        guild = SimpleNamespace(get_member=lambda _: SimpleNamespace(display_name="Vecs"))
        raw = "**Novus Sync Complete**\n\nClan accounts: **100**\n\n**Automatic Discord Tenure Promotions**\n- <@123>: Squire → Duellist\n\n**Failed**\n- <@456>: test"
        cards = manual_audit_embeds(raw, guild, "NOVUS | Sync Complete")
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0].colour.value, CHAMPAGNE)
        self.assertEqual(cards[0].fields[1].name, "Discord Promotions")
        self.assertIn("[Vecs](https://discord.com/users/123)", cards[0].fields[1].value)
        self.assertTrue(cards[0].fields[1].value.endswith("\n\u2800"))
        self.assertFalse(cards[0].fields[-1].value.endswith("\n\u2800"))
        self.assertNotIn("<@", "".join(f.value for f in cards[0].fields))

    def test_many_rows_paginate_without_losing_entries(self):
        guild = SimpleNamespace(get_member=lambda _: None)
        rows = [f"- <@{10000000+i}>: row-{i:03d}" for i in range(250)]
        cards = manual_audit_embeds("**Novus Sync Complete**\n\n**Issues**\n"+"\n".join(rows), guild, "NOVUS | Sync Complete")
        self.assertGreater(len(cards), 1)
        visible = "\n".join(f.value for card in cards for f in card.fields)
        for i in range(250):
            self.assertEqual(visible.count(f"row-{i:03d}"), 1)
        for card in cards:
            self.assertLessEqual(len(card), 6000)
            self.assertLessEqual(len(card.fields), 25)
            self.assertTrue(all(len(f.value) <= 1024 for f in card.fields))
