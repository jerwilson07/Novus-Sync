import datetime as dt
import unittest

from cogs.trial_lifecycle_cog import trial_notice_embed, StatusResponseView
from trial_policy import pathway_guidance, TRIAL_HUB_URL

class TrialNoticeTests(unittest.TestCase):
    def test_routine_notice_headings_and_status_colors(self):
        from novus_brand_palette import BLUE
        for kind in ("midpoint","status"):
            card=trial_notice_embed(kind,"rpp",None)
            self.assertFalse(card.title.startswith("✦"))
            self.assertEqual(card.colour.value,BLUE)
        for kind in ("week","soon","expired"):
            card=trial_notice_embed(kind,"rpp",None)
            self.assertEqual(card.colour.value,0xEAC17B)

    def test_reminder_keeps_progress_and_role_appropriate_commands(self):
        deadline=dt.datetime(2027,1,1,tzinfo=dt.timezone.utc)
        for kind in ("soon","expired","status","extended"):
            card=trial_notice_embed(kind,"rpp",deadline,"**2/8 required CAs confirmed**")
            fields={field.name:field.value for field in card.fields}
            self.assertIn("2/8",fields["Progress"])
            self.assertIn("/rpp",fields["Useful Commands"])
            self.assertIn("!trial",fields["Useful Commands"])
            self.assertIn("!reqs",fields["Useful Commands"])
            self.assertIn("<t:",fields["Deadline"])
        raid=trial_notice_embed("expired","raidtrial",deadline,"2/3 vouches")
        fields={field.name:field.value for field in raid.fields}
        self.assertIn("2/3",fields["Progress"])
        self.assertIn("/vouch",fields["Useful Commands"])
        self.assertNotIn("/vouches",fields["Useful Commands"])
        self.assertNotIn("/rpp",fields["Useful Commands"])
        self.assertIn("remains active",raid.description)

if __name__=="__main__":
    unittest.main()
