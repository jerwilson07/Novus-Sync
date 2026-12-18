"""Regression tests for shared trial progress report presentation."""
import datetime as dt
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch

from cogs.trial_progress_cog import (
    REPORT_COMMANDS, TITLE, TrialProgressCog, compact_rpp_report, deadline_text,
    overflow_report, required_ca_counts, rpp_report_icon,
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
            embed.add_field(name="Clan Points",value="🟩⬛ **50/300 CP**\nPrivate lifetime balance")
            return "remaining"
        with patch("cogs.trial_progress_cog.episode",return_value={"episode_id":7}), \
             patch("trial_cp_notice.notice_enabled",return_value=True), \
             patch("trial_cp_notice.add_trial_cp_notice",side_effect=projection) as lookup:
            with patch.dict("os.environ",{"CP_MEMBERSHIP_APPROVAL_ENABLED":"false"}):
                _,line,_,_=await cog.entry(tc,Obj(),member,now)
                self.assertNotIn("CP",line)
                lookup.assert_not_awaited()
            with patch.dict("os.environ",{"CP_MEMBERSHIP_APPROVAL_ENABLED":"true"}):
                _,line,_,_=await cog.entry(tc,Obj(),member,now)
                self.assertIn("50/300 CP",line)
                self.assertNotIn("Private lifetime balance",line)
                lookup.assert_awaited_once()
