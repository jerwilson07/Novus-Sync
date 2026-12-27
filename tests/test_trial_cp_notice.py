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
        self.assertIn("50 NP remaining",text)
        self.assertIn("NP requirement met",progress_text(dict(self.data,trial_points=320)))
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
        embed.add_field(name="Clan Points",value="Legacy balance")
        with patch("trial_cp_notice.notice_enabled",return_value=True),patch("trial_cp_notice.time.time",return_value=1000):
            self.assertEqual(await add_trial_cp_notice(embed,bot,self.guild,self.member,7),"remaining")
            self.assertIn("250/300",embed.fields[0].value)
            self.assertEqual(embed.fields[0].name,"Novus Points")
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
        self.assertIn("NP requirement pending",card.fields[0].value)
        set_notice_status(card,"unverified")
        self.assertIn("NP verification pending",card.fields[0].value)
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


    def test_graduation_requires_current_extension_and_exact_episode(self):
        from datetime import datetime,timezone
        from trial_cp_notice import require_graduation_projection
        deadline=datetime.fromtimestamp(2000,timezone.utc)
        reviewed={"episode_id":7,"pathway":"raidtrial","deadline":deadline}
        enough=dict(self.data,trial_points=300)
        context=dict(discord_id=20,episode_id=7,pathway="raidtrial",deadline=deadline,
                     projection=enough,now=1000)
        require_graduation_projection(reviewed,**context)
        for change in ({"episode_id":8},{"pathway":"rpp"},{"deadline":datetime.fromtimestamp(3000,timezone.utc)},
                       {"projection":dict(enough,deadline=3000)},{"projection":dict(enough,trial_points=299)},
                       {"projection":dict(enough,observed_at=800)},{"now":2000}):
            with self.assertRaises(ValueError):
                require_graduation_projection(reviewed,**dict(context,**change))
        extended=datetime.fromtimestamp(3000,timezone.utc)
        require_graduation_projection(dict(reviewed,deadline=extended),
            **dict(context,deadline=extended,projection=dict(enough,deadline=3000)))


class TrialMembershipTransitionTests(unittest.IsolatedAsyncioTestCase):
    async def exercise(self,*,stale_deadline=False,shortfall=False,success=False):
        import asyncio
        from datetime import datetime,timezone,timedelta
        from unittest.mock import MagicMock,Mock
        from cogs.verify_cog import VerifyCog,NOVUS_COMMAND_ROLE_IDS,CLAN_FRIEND_ROLE_ID
        now=datetime.now(timezone.utc).replace(microsecond=0)
        deadline=now+timedelta(days=3)
        roles={rid:Obj(id=rid) for rid in set(ROLE_IDS.values())|{CLAN_FRIEND_ROLE_ID}}
        member=Obj(id=20,bot=False,roles=[roles[ROLE_IDS[k]] for k in ("verified","trial member","squire")],
                   edit=AsyncMock(),add_roles=AsyncMock(),remove_roles=AsyncMock())
        confirmed=Obj(id=20,bot=False,roles=[roles[ROLE_IDS[k]] for k in ("verified","member","duellist")])
        guild=Obj(id=GUILD_ID,get_role=roles.get,
                  fetch_member=AsyncMock(side_effect=[member,member,confirmed,confirmed]))
        actor=Obj(id=99,roles=[Obj(id=next(iter(NOVUS_COMMAND_ROLE_IDS)))])
        tc=Obj(trial_timing=AsyncMock(return_value=("raidtrial",now-timedelta(days=1),deadline)))
        cog=Obj(lock=lambda _:asyncio.Lock(),bot=Obj(get_cog=lambda _:tc),log_approval=AsyncMock(return_value=True))
        projection=dict(guild_id=GUILD_ID,discord_id=20,episode_id=7,
            observed_at=int(now.timestamp()),membership_observed_at=int(now.timestamp()),
            deadline=int(deadline.timestamp()),trial_points=299 if shortfall else 300,
            lifetime_points=600,required_trial_points=300)
        reviewed={"episode_id":7,"pathway":"raidtrial",
                  "deadline":deadline-timedelta(days=1) if stale_deadline else deadline}
        intent=Mock()
        connection=MagicMock()
        connection.__enter__.return_value.execute.return_value.fetchall.return_value=[(7,)]
        with patch.dict("os.environ",{"CP_MEMBERSHIP_APPROVAL_ENABLED":"true"}), \
             patch("cogs.verify_cog.sqlite3.connect",return_value=connection), \
             patch("cogs.trial_kc_eligibility_cog.episode",return_value={"episode_id":7}), \
             patch("trial_cp_projection_client.projection_provider",return_value=AsyncMock(return_value=projection)):
            if success:
                result=await VerifyCog.approve_member(cog,guild,actor,member,pathway="Raid Trial",
                    pathway_verified=True,authorize_transition=intent,trial_evidence=reviewed)
                self.assertEqual(result[0],confirmed)
                intent.assert_called_once()
                self.assertEqual(intent.call_args.args[0],7)
                member.edit.assert_awaited_once()
                target={r.id for r in member.edit.call_args.kwargs["roles"]}
                self.assertEqual(target,{ROLE_IDS[key] for key in ("verified","member","duellist")})
            else:
                with self.assertRaises(ValueError):
                    await VerifyCog.approve_member(cog,guild,actor,member,pathway="Raid Trial",
                        pathway_verified=True,authorize_transition=intent,trial_evidence=reviewed)
                intent.assert_not_called()
                member.edit.assert_not_awaited()
            member.add_roles.assert_not_awaited()
            member.remove_roles.assert_not_awaited()

    async def test_review_open_during_extension_cannot_graduate(self):
        await self.exercise(stale_deadline=True)

    async def test_pathway_complete_below_300_cannot_graduate(self):
        await self.exercise(shortfall=True)

    async def test_current_trial_graduates_to_duellist_in_one_edit(self):
        await self.exercise(success=True)
