import datetime as dt
import unittest
from cogs.trial_lifecycle_cog import midpoint_due, trial_notice_embed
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
        for pathway,command in (("kc","!reqs"),("rpp","/rpp"),("raidtrial","!raidtrial")):
            card=trial_notice_embed("midpoint",pathway,end,"Remaining requirements")
            fields={field.name:field.value for field in card.fields}
            self.assertIn("Midpoint Check",card.title)
            self.assertIn(command,fields["Useful Commands"])
            self.assertIn("Remaining requirements",fields["Progress"])
