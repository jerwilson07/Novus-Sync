import unittest
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock,patch
import discord
from novus_roles import GUILD_ID,ROLE_IDS
from trial_cp_notice import add_trial_cp_notice,valid_projection,progress_text

class TrialCPNoticeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guild=Obj(id=GUILD_ID)
        self.member=Obj(id=20,bot=False,roles=[Obj(id=ROLE_IDS[x]) for x in ("verified","trial member")])
        self.data=dict(guild_id=GUILD_ID,discord_id=20,episode_id=7,
            observed_at=1000,membership_observed_at=990,deadline=2000,
            trial_points=250,lifetime_points=600,required_trial_points=300)

    def test_progress_uses_separate_balances(self):
        self.assertTrue(valid_projection(self.data,discord_id=20,episode_id=7,now=1000))
        text=progress_text(self.data)
        self.assertIn("250/300",text)
        self.assertIn("600",text)
        self.assertIn("50 CP remaining",text)
        self.assertIn("CP requirement met",progress_text(dict(self.data,trial_points=320)))
        for patch_data in (dict(episode_id=8),dict(observed_at=800),dict(trial_points=601),dict(deadline=1000),dict(required_trial_points=0),dict(discord_id=21)):
            self.assertFalse(valid_projection(dict(self.data,**patch_data),discord_id=20,episode_id=7,now=1000))

    async def test_disabled_no_lookup_or_field(self):
        bot=Obj(trial_cp_notice_provider=AsyncMock(return_value=self.data))
        embed=discord.Embed(title="Trial Member Ready for Staff Review")
        with patch("trial_cp_notice.notice_enabled",return_value=False):
            self.assertIsNone(await add_trial_cp_notice(embed,bot,self.guild,self.member,7))
        bot.trial_cp_notice_provider.assert_not_awaited()
        self.assertEqual(len(embed.fields),0)

    async def test_enabled_updates_same_field_and_fails_closed(self):
        bot=Obj(trial_cp_notice_provider=AsyncMock(return_value=self.data))
        embed=discord.Embed(title="Trial Member Ready for Staff Review")
        embed.set_footer(text="Novus Sync - Trial Review | 7 | raidtrial")
        with patch("trial_cp_notice.notice_enabled",return_value=True),patch("trial_cp_notice.time.time",return_value=1000):
            self.assertEqual(await add_trial_cp_notice(embed,bot,self.guild,self.member,7),"remaining")
            self.assertIn("250/300",embed.fields[0].value)
            bot.trial_cp_notice_provider.return_value=dict(self.data,episode_id=9)
            self.assertEqual(await add_trial_cp_notice(embed,bot,self.guild,self.member,7),"unverified")
            self.assertIn("Awaiting verification",embed.fields[0].value)
            self.assertEqual(len(embed.fields),1)
        self.assertEqual(embed.footer.text,"Novus Sync - Trial Review | 7 | raidtrial")

    def test_completion_title_status_and_brand_match_state(self):
        from trial_cp_notice import set_notice_status,READY_TITLE,PENDING_TITLE,graduation_credit_text
        from novus_brand_palette import CHAMPAGNE
        from novus_artwork import ARTWORK_URLS
        card=discord.Embed(title=READY_TITLE)
        card.set_footer(text="Novus Sync - Trial Review | 7 | raidtrial")
        set_notice_status(card,"remaining")
        self.assertEqual(card.title,PENDING_TITLE)
        self.assertIn("CP requirement pending",card.fields[0].value)
        set_notice_status(card,"unverified")
        self.assertIn("CP verification pending",card.fields[0].value)
        set_notice_status(card,"met")
        self.assertEqual(card.title,READY_TITLE)
        self.assertEqual(card.color.value,CHAMPAGNE)
        self.assertEqual(card.thumbnail.url,ARTWORK_URLS["icon"])
        self.assertEqual(len(card.fields),1)
        self.assertIn("Staff approval pending",card.fields[0].value)
        self.assertIn("carry forward",graduation_credit_text())
        self.assertEqual(card.footer.text,"Novus Sync - Trial Review | 7 | raidtrial")

    def test_shared_notice_omits_lifetime_and_comparison_ignores_proxy(self):
        from trial_cp_notice import notice_content_key
        self.assertNotIn("Lifetime",progress_text(self.data,include_lifetime=False))
        self.assertNotIn("Lifetime",progress_text(None,include_lifetime=False))
        self.assertIn("250/300",progress_text(self.data,include_lifetime=False))
        card=discord.Embed(title="Trial")
        card.set_thumbnail(url="https://example.com/icon.png")
        raw=card.to_dict()
        raw["thumbnail"]["proxy_url"]="https://example.com/proxy.png"
        raw["thumbnail"]["width"]=512
        self.assertEqual(notice_content_key(card),notice_content_key(discord.Embed.from_dict(raw)))

    async def test_expired_review_does_not_satisfy_normal_projection(self):
        from trial_cp_notice import deadline_review_status
        data=dict(self.data,deadline=999)
        self.assertFalse(valid_projection(data,discord_id=20,episode_id=7,now=1000))
        self.assertTrue(valid_projection(data,discord_id=20,episode_id=7,now=1000,review_deadline=999))
        self.assertFalse(valid_projection(data,discord_id=20,episode_id=7,now=1000,review_deadline=998))
        bot=Obj(trial_cp_notice_provider=AsyncMock(return_value=data))
        card=discord.Embed()
        with patch("trial_cp_notice.notice_enabled",return_value=True),patch("trial_cp_notice.time.time",return_value=1000):
            state=await add_trial_cp_notice(card,bot,self.guild,self.member,7,include_lifetime=False,review_deadline=999)
        bot.trial_cp_notice_provider.assert_awaited_once_with(20,7,review_deadline=999)
        self.assertEqual(state,"remaining")
        self.assertNotIn("Lifetime",card.fields[0].value)
        self.assertIn("staff-approved extension",deadline_review_status(state,True))
        self.assertNotIn("Pathway requirements met",deadline_review_status(state,False))
