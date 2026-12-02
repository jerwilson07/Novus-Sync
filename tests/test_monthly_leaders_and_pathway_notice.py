import unittest
import datetime as dt
from cogs.council_analytics_cog import monthly_pvm_card,top_gain_members
from cogs.trial_kc_eligibility_cog import rpp_pathway_notice

class MonthlyLeadersAndNoticeTests(unittest.TestCase):
    def test_both_leaders_have_ten_and_spacing_without_coverage_field(self):
        rows=top_gain_members({i:1000-i for i in range(1,13)},limit=10)
        card=monthly_pvm_card({"top_pvmers":rows,"top_raiders":rows})
        self.assertEqual([f.name for f in card.fields],["Top 10 PvMers • Monthly KC gained","Top 10 Raiders • Monthly KC"])
        self.assertTrue(card.fields[0].value.endswith("\n\u2800"))
        self.assertIn("**10.**",card.fields[1].value)
    def test_rpp_notice_has_real_progress_command(self):
        notice=rpp_pathway_notice(123,dt.datetime(2027,1,1,tzinfo=dt.timezone.utc))
        self.assertIn("`/rpp` My progress",notice)
        self.assertIn("`!rpp` Requirements",notice)
        self.assertIn("`!reqs` Membership requirements",notice)
        self.assertNotIn("/top",notice)
        self.assertIn("CAs carry over.\n\n**New deadline:**",notice)
        self.assertTrue(notice.endswith("`!rpp` Requirements\n`/rpp` My progress\n`!reqs` Membership requirements"))
