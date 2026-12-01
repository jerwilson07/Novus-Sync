import datetime as dt
import unittest
from cogs.trial_progress_cog import repost_due

class TrialReportRepostTests(unittest.TestCase):
    def test_both_thresholds_required(self):
        now=dt.datetime(2026,12,1,tzinfo=dt.timezone.utc)
        self.assertFalse(repost_due(now-dt.timedelta(days=6),now,100))
        self.assertFalse(repost_due(now-dt.timedelta(days=30),now,29))
        self.assertTrue(repost_due(now-dt.timedelta(days=7),now,30))
        self.assertTrue(repost_due(now-dt.timedelta(days=14),now,60))
