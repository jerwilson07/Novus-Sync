"""Regression tests for shared trial progress report presentation."""
import datetime as dt
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch

from cogs.trial_progress_cog import (
    REPORT_COMMANDS, OLD_REPORT_COMMANDS, TITLE, TrialProgressCog, compact_rpp_report, deadline_text,
    overflow_report, required_ca_counts, rpp_report_icon, correct_report_header,
    refresh_trial_resource_panel, OLD_TRIAL_RESOURCE_PANEL, TRIAL_RESOURCE_PANEL, HUB, GUILD,
    refresh_raid_trial_guide, OLD_VOUCH_GUIDE, VOUCH_GUIDE, VOUCH_GUIDE_MESSAGE_ID,
)
from novus_logging import STATUS_PENDING, STATUS_X, check


class TrialReportClarityTests(unittest.IsolatedAsyncioTestCase):
    def test_ca_icon_requires_both_gates(self):
        self.assertEqual(required_ca_counts(), {
            "Mad Angel":3,"Whisperer":2,"Leviathan":2,"Corrupted Gauntlet":2,"Yama":2})
        self.assertEqual(rpp_report_icon(50,25,25,None,3), STATUS_PENDING)
        self.assertEqual(rpp_report_icon(0,25,25,None,3), STATUS_X)
        self.assertEqual(rpp_report_icon(50,25,25,1,3), STATUS_X)
        self.assertEqual(rpp_report_icon(1,25,25,3,3), STATUS_X)
        self.assertEqual(rpp_report_icon(None,25,25,3,3), STATUS_PENDING)
        self.assertEqual(rpp_report_icon(None,25,25,1,3), STATUS_X)
        self.assertEqual(rpp_report_icon(None,25,25,None,3), STATUS_PENDING)
        self.assertEqual(rpp_report_icon(25,25,25,-1,3), STATUS_PENDING)
        self.assertEqual(rpp_report_icon(25,25,25,4,3), STATUS_PENDING)
        self.assertEqual(rpp_report_icon(50,25,25,3,3), check())
        self.assertEqual(rpp_report_icon(5,5,5), check())

    def test_compaction_cannot_turn_missing_cas_green(self):
        raw = ("### Raid Prep Program\n"
               f"{check()} Mad Angel: 50/25 • ?/3 CAs\n"
               f"{check()} Whisperer: 10/10 • 1/1 CAs\n"
               f"{check()} Leviathan: 100/20 KC\n"
               f"{check()} Corrupted Gauntlet: 24/5-10 • 0/2 CAs\n"
               f"{check()} Yama: 0/10 • ?/2 CAs\n"
               f"{check()} CoX: 5/5 KC")
        result = compact_rpp_report(raw)
        self.assertIn(f"{STATUS_PENDING} Mad Angel: 50/25 • ?/3 CAs",result)
        self.assertIn(f"{STATUS_PENDING} Whisperer: 10/10 • ?/2 CAs",result)
        self.assertIn(f"{STATUS_PENDING} Leviathan: 100/20 • ?/2 CAs",result)
        self.assertIn(f"{STATUS_X} Corrupted Gauntlet: 24/5 • 0/2 CAs",result)
        self.assertIn(f"{STATUS_X} Yama: 0/10 • ?/2 CAs",result)
        self.assertIn(f"{check()} CoX: 5/5",result)
        self.assertEqual(compact_rpp_report(result),result)

    def test_compact_dates_and_clickable_names(self):
        now=dt.datetime(2026,12,17,20,tzinfo=dt.timezone.utc)
        deadline=dt.datetime(2027,1,4,20,tzinfo=dt.timezone.utc)
        self.assertEqual(deadline_text(deadline,now),"18 days remaining · Jan 4")
        self.assertIn("1 day remaining",deadline_text(now+dt.timedelta(days=1),now))
        self.assertIn("Deadline passed",deadline_text(now-dt.timedelta(days=1),now))
        footer="-# Last updated: December 17, 2026"
        content=f"## {TITLE}\n<@21>\n\n### KC Progression\n**<@21>**\n21/200 KC\n\n{REPORT_COMMANDS}\n{footer}"
        header,pages=overflow_report(content,[Obj(id=21,display_name="Test Member")],footer)
        self.assertIn("**[Test Member](https://discord.com/users/21)**",pages[0][0].description)
        self.assertNotIn("<@21>",header+pages[0][0].description)
        self.assertIn(REPORT_COMMANDS,header)

    async def test_shared_cp_is_disabled_until_ranking_active(self):
        cog=TrialProgressCog.__new__(TrialProgressCog)
        cog.bot=Obj()
        tc=Obj(trial_timing=AsyncMock(return_value=(None,None,None)))
        member=Obj(id=21,mention="<@21>")
        now=dt.datetime(2026,12,17,20,tzinfo=dt.timezone.utc)
        async def projection(embed,*args,**kwargs):
            self.assertIs(kwargs["include_lifetime"],False)
            embed.add_field(name="Novus Points",value="🟩⬛ **50/300 NP**\nPrivate lifetime balance")
            return "remaining"
        with patch("cogs.trial_progress_cog.episode",return_value={"episode_id":7}), \
             patch("trial_cp_notice.notice_enabled",return_value=True), \
             patch("trial_cp_notice.add_trial_cp_notice",side_effect=projection) as lookup:
            with patch.dict("os.environ",{"CP_MEMBERSHIP_APPROVAL_ENABLED":"false"}):
                _,line,_,_=await cog.entry(tc,Obj(),member,now)
                self.assertNotIn("NP",line)
                lookup.assert_not_awaited()
            with patch.dict("os.environ",{"CP_MEMBERSHIP_APPROVAL_ENABLED":"true"}):
                _,line,_,_=await cog.entry(tc,Obj(),member,now)
                self.assertIn("50/300 NP",line)
                self.assertNotIn("Private lifetime balance",line)
                lookup.assert_awaited_once()

    def test_staff_only_vouches_label_preserves_members_and_footer(self):
        old=f"## {TITLE}\n\n{OLD_REPORT_COMMANDS}\n\n-# Last updated: December 18, 2026"
        revised=correct_report_header(old)
        self.assertIn(REPORT_COMMANDS,revised)
        self.assertIn("Staff review",revised)
        self.assertNotIn("View vouches",revised)
        self.assertEqual(correct_report_header(revised),revised)

    def panel(self,content=OLD_TRIAL_RESOURCE_PANEL,author=55):
        return Obj(id=77,author=Obj(id=author),content=content,webhook_id=None,
                   attachments=[],embeds=[],components=[],pinned=True,edit=AsyncMock())

    def hub(self,*messages,pinned=()):
        async def history(**kwargs):
            for message in messages:
                yield message
        async def pins(**kwargs):
            for message in pinned:
                yield message
        return Obj(id=HUB,guild=Obj(id=GUILD),history=history,pins=pins,fetch_message=AsyncMock())

    async def test_only_exact_unique_bot_owned_panel_updated_in_place(self):
        original=self.panel()
        confirmed=self.panel(TRIAL_RESOURCE_PANEL)
        other=self.panel("Another unrelated announcement")
        hub=self.hub(original,other)
        hub.fetch_message.side_effect=[original,confirmed]
        self.assertEqual(await refresh_trial_resource_panel(hub,55),"updated")
        original.edit.assert_awaited_once()
        self.assertEqual(original.edit.await_args.kwargs["content"],TRIAL_RESOURCE_PANEL)
        other.edit.assert_not_awaited()
        self.assertEqual(hub.fetch_message.await_count,2)
        self.assertIn("updated daily",TRIAL_RESOURCE_PANEL)
        self.assertNotIn("300 NP",TRIAL_RESOURCE_PANEL)

    async def test_launch_resource_panel_updates_existing_copy_only(self):
        from unittest.mock import patch
        from cogs.trial_progress_cog import LAUNCH_TRIAL_RESOURCE_PANEL
        original=self.panel(TRIAL_RESOURCE_PANEL)
        confirmed=self.panel(LAUNCH_TRIAL_RESOURCE_PANEL)
        hub=self.hub(original)
        hub.fetch_message.side_effect=[original,confirmed]
        with patch("cogs.trial_progress_cog.guide_channel",return_value=Obj(id=123)):
            self.assertEqual(await refresh_trial_resource_panel(hub,55),"updated")
        self.assertEqual(original.edit.await_args.kwargs["content"],LAUNCH_TRIAL_RESOURCE_PANEL)
        self.assertIn("300 eligible trial NP",LAUNCH_TRIAL_RESOURCE_PANEL)
        self.assertIn("`/rank`",LAUNCH_TRIAL_RESOURCE_PANEL)
        self.assertLess(len(LAUNCH_TRIAL_RESOURCE_PANEL),2000)
        self.assertEqual(await refresh_trial_resource_panel(self.hub(confirmed),55),"current")

    async def test_unowned_or_changed_panel_not_replaced(self):
        unowned=self.panel(author=99)
        hub=self.hub(unowned)
        self.assertEqual(await refresh_trial_resource_panel(hub,55),"manual")
        unowned.edit.assert_not_awaited()
        hub.fetch_message.assert_not_awaited()

        original=self.panel()
        changed=self.panel(OLD_TRIAL_RESOURCE_PANEL+"\nStaff update")
        hub=self.hub(original)
        hub.fetch_message.return_value=changed
        self.assertEqual(await refresh_trial_resource_panel(hub,55),"changed")
        original.edit.assert_not_awaited()
        changed.edit.assert_not_awaited()

    async def test_duplicate_missing_or_current_resources_do_not_send(self):
        original=self.panel()
        second=self.panel()
        second.id=78
        self.assertEqual(await refresh_trial_resource_panel(self.hub(original,second),55),"ambiguous")
        self.assertEqual(await refresh_trial_resource_panel(self.hub(),55),"not_found")
        current=self.panel(TRIAL_RESOURCE_PANEL,author=99)
        self.assertEqual(await refresh_trial_resource_panel(self.hub(current),55),"current")
        for message in (original,second,current):
            message.edit.assert_not_awaited()

    async def test_exact_pinned_raid_trial_guide_updated_and_verified(self):
        old=self.panel(OLD_VOUCH_GUIDE)
        old.id=VOUCH_GUIDE_MESSAGE_ID
        confirmed=self.panel(VOUCH_GUIDE)
        confirmed.id=VOUCH_GUIDE_MESSAGE_ID
        hub=self.hub()
        hub.fetch_message.side_effect=[old,confirmed]
        self.assertEqual(await refresh_raid_trial_guide(hub,55),"updated")
        old.edit.assert_awaited_once()
        self.assertEqual(old.edit.await_args.kwargs["content"],VOUCH_GUIDE)
        self.assertEqual(hub.fetch_message.await_count,2)
        for call in hub.fetch_message.await_args_list:
            self.assertEqual(call.args,(VOUCH_GUIDE_MESSAGE_ID,))
        self.assertIn("full Novus members or staff",VOUCH_GUIDE)
        self.assertNotIn("300 NP",VOUCH_GUIDE)

    async def test_raid_trial_guide_preserves_unowned_unpinned_or_changed_message(self):
        for author,pinned,content,result in (
            (99,True,OLD_VOUCH_GUIDE,"manual"),
            (55,False,OLD_VOUCH_GUIDE,"manual"),
            (55,True,OLD_VOUCH_GUIDE+" Staff edit","changed"),
            (55,True,VOUCH_GUIDE,"current"),
        ):
            with self.subTest(result=result):
                msg=self.panel(content,author)
                msg.id=VOUCH_GUIDE_MESSAGE_ID
                msg.pinned=pinned
                hub=self.hub()
                hub.fetch_message.return_value=msg
                self.assertEqual(await refresh_raid_trial_guide(hub,55),result)
                msg.edit.assert_not_awaited()

    async def test_old_pinned_panel_outside_history_is_found(self):
        original=self.panel()
        confirmed=self.panel(TRIAL_RESOURCE_PANEL)
        hub=self.hub(pinned=[original])
        hub.fetch_message.side_effect=[original,confirmed]
        self.assertEqual(await refresh_trial_resource_panel(hub,55),"updated")
        original.edit.assert_awaited_once()

    async def test_pinned_panel_deduplicates_history_and_holds_conflicting_title(self):
        original=self.panel()
        confirmed=self.panel(TRIAL_RESOURCE_PANEL)
        hub=self.hub(original,pinned=[original])
        hub.fetch_message.side_effect=[original,confirmed]
        self.assertEqual(await refresh_trial_resource_panel(hub,55),"updated")
        original.edit.assert_awaited_once()
        original.edit.reset_mock()
        other=self.panel("## ✦ Novus | Trial Member Resources\nStaff revision")
        other.id=78
        hub=self.hub(original,pinned=[original,other])
        self.assertEqual(await refresh_trial_resource_panel(hub,55),"ambiguous")
        original.edit.assert_not_awaited()
        hub.fetch_message.assert_not_awaited()
