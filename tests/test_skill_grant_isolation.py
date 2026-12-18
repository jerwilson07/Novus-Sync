"""Prove that existing CA writers cannot compete with CP rank authorization."""
import datetime as dt
import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace as S
from unittest.mock import Mock, patch

from cogs import runeprofile_cog as rp
from cogs import diary_verification_cog as bridge


class SkillGrantIsolation(unittest.IsolatedAsyncioTestCase):
    async def test_ca_writer_and_historical_correction_hold_in_ranking_mode(self):
        cog=S(bot=S(get_cog=Mock(side_effect=AssertionError("legacy writer reached"))))
        guild=S(id=rp.GUILD)
        with patch.dict(os.environ,{"CP_MEMBERSHIP_APPROVAL_ENABLED":"true"}):
            self.assertTrue(await rp.RuneProfileCog.award_verified_roles(cog,guild,"2026-12-17"))
            await rp.RuneProfileCog.correct_initial_awards(cog,guild,"2026-11-26")
        cog.bot.get_cog.assert_not_called()

    async def test_bridge_mode_is_explicit_and_nonsecret(self):
        for env,expected in (({},False),({"CP_MEMBERSHIP_APPROVAL_ENABLED":"true"},True),({"CP_MEMBERSHIP_APPROVAL_ENABLED":"false"},False)):
            p=bridge.bridge_payload({"1":{"joined":"2026-01-01"}},environ=env)
            self.assertIs(p["ranking_membership_mode"],expected)
            self.assertEqual(p["version"],1)
            self.assertEqual(p["guild"],rp.GUILD)
            self.assertEqual(p["members"],{"1":{"joined":"2026-01-01"}})

    async def test_report_never_recommends_unearned_ca_rank_in_ranking_mode(self):
        with tempfile.TemporaryDirectory() as folder:
            path=folder+"/ca.db"
            now=dt.datetime.now(rp.ET)
            with sqlite3.connect(path) as conn:
                conn.executescript("""
                    CREATE TABLE runeprofile_audit_days(day,finished_at);
                    CREATE TABLE links(discord_id,rsn,wom_id,guild_id);
                    CREATE TABLE runeprofile_snapshots(wom_id,rsn,tier,points,checked_at,status);
                    CREATE TABLE runeprofile_ca_awards(discord_id,tier,reported,awarded_at);
                """)
                conn.execute("INSERT INTO runeprofile_audit_days VALUES (?,?)",(now.date().isoformat(),now.isoformat()))
                for member_id,tier in ((1,"Master"),(2,"Grandmaster"),(3,"Master")):
                    name=f"rsn{member_id}"
                    conn.execute("INSERT INTO links VALUES (?,?,?,?)",(member_id,name,member_id,rp.GUILD))
                    conn.execute("INSERT INTO runeprofile_snapshots VALUES (?,?,?,?,?,?)",(member_id,name,tier,100,now.isoformat(),"tracked"))
                conn.execute("INSERT INTO runeprofile_ca_awards VALUES (?,?,?,?)",(3,"Master",0,now.isoformat()))
            members={n:S(id=n,bot=False,roles=[S(id=rp.MASTER)] if n in (2,3) else []) for n in (1,2,3)}
            roles={rp.MASTER:S(name="Master"),rp.GRANDMASTER:S(name="Grandmaster")}
            guild=S(id=rp.GUILD,get_role=roles.get,get_member=members.get)
            cog=S(bot=S(get_cog=Mock(return_value=object())))
            def membership(name,wid,roster):
                return {"role":"squire","player":{"displayName":name}}
            with patch.object(rp,"db",side_effect=lambda:sqlite3.connect(path)), patch.object(rp,"has_novus_member_role",return_value=True), patch.object(rp,"find_primary_wom_membership",side_effect=membership), patch.object(rp,"primary_name",side_effect=lambda name:name), patch.object(rp,"tenure_gate",return_value=(True,None)):
                with patch.dict(os.environ,{"CP_MEMBERSHIP_APPROVAL_ENABLED":"false"}):
                    lines,_,ingame=rp.RuneProfileCog.promotion_report(cog,guild,[])
                    self.assertTrue(any("<@1>" in line and "pending" in line for line in lines))
                    self.assertTrue(any("<@2>" in line for line in ingame))
                with patch.dict(os.environ,{"CP_MEMBERSHIP_APPROVAL_ENABLED":"true"}):
                    lines,coverage,ingame=rp.RuneProfileCog.promotion_report(cog,guild,[])
                    self.assertEqual(len(lines),1)
                    self.assertIn("<@3>",lines[0])
                    self.assertEqual(len(ingame),1)
                    self.assertIn("<@3>",ingame[0])
                    self.assertIn("3 members",coverage)
                    self.assertIn("CP eligibility",coverage)
