import unittest
import datetime as dt
from cogs.council_analytics_cog import monthly_pvm_card,top_gain_members,weighted_pvm_leaders,PVM_SCORE_VERSION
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
        self.assertIn("`!trial` Trial pathways",notice)
        self.assertIn("`!reqs` Membership requirements",notice)
        self.assertNotIn("/top",notice)
        self.assertIn("CAs carry over.\n\n**New deadline:**",notice)
        self.assertTrue(notice.endswith("`!rpp` Requirements\n`/rpp` My progress\n`!reqs` Membership requirements"))

class WeightedPvMTests(unittest.TestCase):
    def entry(self,pid,kc,ehb):
        rows=[{"metric":"kraken","start":0,"end":kc,"gained":kc}]
        if ehb is not None:
            rows.append({"metric":"ehb","start":10.5,"end":10.5+ehb,"gained":ehb})
        return {"player":{"id":pid},"startDate":"2026-11-01T00:00:00Z","endDate":"2026-11-30T00:00:00Z","data":rows}
    def test_ehb_weight_and_alt_aggregation(self):
        data=[self.entry(1,500,100),self.entry(2,2000,35),self.entry(3,250,50)]
        out=weighted_pvm_leaders(data,{1:11,2:22,3:11})
        self.assertEqual([r["member_id"] for r in out["top_pvmers"]],[11,22])
        self.assertEqual(out["top_pvmers"][0]["score"],81.25)
        self.assertEqual(out["top_pvmers"][0]["ehb"],150)
        self.assertEqual(out["top_pvmers"][0]["kc"],750)
        self.assertEqual(out["pvm_score_version"],PVM_SCORE_VERSION)
        card=monthly_pvm_card({**out,"top_raiders":[]})
        self.assertIn("150.0 EHB",card.fields[0].value)
        self.assertIn("70% EHB • 30% KC",card.fields[0].value)
    def test_missing_ehb_or_alt_is_not_zero(self):
        out=weighted_pvm_leaders([self.entry(1,100,5),self.entry(2,300,None),self.entry(3,100,9)],{1:11,2:22,3:11,4:11})
        self.assertEqual(out["top_pvmers"],[])
        self.assertEqual(out["pvm_score_covered_members"],0)
