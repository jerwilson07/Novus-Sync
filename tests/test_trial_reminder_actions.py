import datetime as dt
import unittest
import discord
from cogs.trial_reminder_actions import recommendation, progress_summary, action_marker, TrialActionView, APPLY_ID, SUPPORT_ID
from trial_policy import RAIDS, EXTRAS
from rpp_progress import RPP_KC, RPP_CA

class TrialReminderActionsTests(unittest.TestCase):
    def setUp(self):
        self.now = dt.datetime(2026, 12, 6, tzinfo=dt.timezone.utc)
        self.values = {key: 0 for _,key in RAIDS+EXTRAS}
    def payload(self, values, ca=None):
        return {"values":values,"snapshot":self.now.isoformat(),"runeprofile":ca}
    def test_near_kc_and_direct_eligibility(self):
        self.values["chambers_of_xeric"] = 185
        p = self.payload(self.values)
        self.assertIn("Continue KC", recommendation("kc",p,self.now))
        self.assertIn("15 raid KC remaining", progress_summary("kc",p,self.now))
        self.values["chambers_of_xeric"] = 200
        self.assertIn("Direct-entry", recommendation("raidtrial",p,self.now))
        self.values["chambers_of_xeric"] = 100
        self.values["tzkal_zuk"] = 1
        self.assertIn("100/100", progress_summary("kc",p,self.now))
    def test_raid_trial_and_unverified_progress(self):
        self.values["theatre_of_blood"] = 30
        ca={"status":"verified","tier":"Master","points":1200,"updated":"2026-12-06","tasks":{"data":[]}}
        self.assertIn("Consider Raid Trial", recommendation("kc",self.payload(self.values,ca),self.now))
        self.assertIn("vouch requirement is met", recommendation("raidtrial",None,self.now,count=3))
        self.assertIn("2/3", progress_summary("raidtrial",None,self.now,2))
        self.assertIn("could not be verified", progress_summary("raidtrial",None,self.now))
        self.assertIn("Update Wise Old Man", recommendation("kc",None,self.now))
        self.assertIn("At least", progress_summary("kc",self.payload({"theatre_of_blood":10}),self.now))
    def test_rpp_verified_benchmarks(self):
        self.values.update({k:lo for _,k,lo,_ in RPP_KC})
        tasks=[{"index":i,"name":n,"monster":m,"completed":True,"exempt":False} for i,n,m in RPP_CA]
        ca={"status":"verified","tier":"Hard","points":500,"updated":"2026-12-06","tasks":{"data":tasks}}
        p=self.payload(self.values,ca)
        self.assertIn("11/11",progress_summary("rpp",p,self.now))
        self.assertIn("benchmarks are met",recommendation("rpp",p,self.now))
        ca["updated"]="2026-11-01"
        self.assertIn("unverified",progress_summary("rpp",p,self.now))
    def test_footer_identity(self):
        card=discord.Embed().set_footer(text="Novus Sync - Trial Management • final week 4 1797000000")
        self.assertEqual(action_marker(card).groups(),("final week","4","1797000000"))
        self.assertIsNone(action_marker(discord.Embed()))

class TrialReminderViewTests(unittest.IsolatedAsyncioTestCase):
    async def test_buttons_are_persistent(self):
        view=TrialActionView(None)
        self.assertTrue(view.is_persistent())
        self.assertEqual({c.custom_id for c in view.children if c.custom_id},{APPLY_ID,SUPPORT_ID})
