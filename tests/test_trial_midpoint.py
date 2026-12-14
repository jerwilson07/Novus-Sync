import datetime as dt
import unittest
from cogs.trial_lifecycle_cog import midpoint_due, final_week_due, trial_notice_embed
from trial_policy import trial_deadline

class TrialMidpointTests(unittest.TestCase):
    def test_midpoint_and_bounded_catchup(self):
        start=dt.datetime(2026,11,1,12,tzinfo=dt.timezone.utc)
        for pathway in ("kc","rpp","raidtrial"):
            end=trial_deadline(start,pathway)
            middle=start+(end-start)/2
            self.assertFalse(midpoint_due(pathway,start,end,middle-dt.timedelta(seconds=1)))
            self.assertTrue(midpoint_due(pathway,start,end,middle))
            self.assertTrue(midpoint_due(pathway,start,end,middle+dt.timedelta(hours=24)))
            self.assertFalse(midpoint_due(pathway,start,end,middle+dt.timedelta(hours=48)))
            self.assertFalse(midpoint_due(pathway,start,end,end-dt.timedelta(hours=24)))
            self.assertFalse(midpoint_due(pathway,start,end+dt.timedelta(days=7),end))
        self.assertFalse(midpoint_due("unknown",start,end,start))
        self.assertFalse(midpoint_due("rpp",None,end,start))

    def test_contextual_guidance(self):
        end=dt.datetime(2027,1,1,tzinfo=dt.timezone.utc)
        for pathway,command in (("kc","!reqs"),("rpp","/rpp"),("raidtrial","!trial")):
            card=trial_notice_embed("midpoint",pathway,end,"Remaining requirements")
            fields={field.name:field.value for field in card.fields}
            self.assertIn("Midpoint Check",card.title)
            self.assertIn(command,fields["Useful Commands"])
            self.assertIn("Remaining requirements",fields["Progress"])

    def test_final_week_window_and_card(self):
        end=dt.datetime(2027,1,1,tzinfo=dt.timezone.utc)
        self.assertFalse(final_week_due(end,end-dt.timedelta(days=7,seconds=1)))
        self.assertTrue(final_week_due(end,end-dt.timedelta(days=7)))
        self.assertTrue(final_week_due(end,end-dt.timedelta(days=6,hours=12)))
        self.assertFalse(final_week_due(end,end-dt.timedelta(hours=24)))
        self.assertFalse(final_week_due(end,end))
        self.assertFalse(final_week_due(None,end))
        for pathway in ("kc","rpp","raidtrial"):
            card=trial_notice_embed("week",pathway,end,"Remaining requirements")
            self.assertIn("Final Week",card.title)
            self.assertIn("Progress",{f.name for f in card.fields})

    def test_rpp_reminder_reads_canonical_and_historical_cross(self):
        from cogs.trial_lifecycle_cog import personalized_instruction
        from novus_logging import STATUS_X
        for mark in (STATUS_X, "✖️"):
            text, ready = personalized_instruction("rpp", f"**2/5 required CAs**\n{mark} CoX: 2/10 KC", False, False)
            self.assertIn("CoX: 8 more KC to minimum", text)
            self.assertFalse(ready)
