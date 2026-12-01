import datetime as dt
import unittest
from zoneinfo import ZoneInfo

from cogs.trial_kc_eligibility_cog import kc_qualification, trial_deadline, rpp_display_fields
from rpp_progress import rpp_progress, RPP_CA
from novus_logging import check, STATUS_WARNING, STATUS_X
from cogs.trial_progress_cog import due, kc_eligibility_text, raidtrial_review_text, rpp_review_text, REVIEW_LINK, OLD_REVIEW_LINK, LINK, place_membership_links

class TrialKCEligibilityTests(unittest.TestCase):
    def test_standard_total_includes_supported_raid_modes_only(self):
        values={"chambers_of_xeric":50,"chambers_of_xeric_challenge_mode":20,
                "theatre_of_blood":40,"theatre_of_blood_hard_mode":10,
                "tombs_of_amascut_expert":50,"the_fractured_archive":30,
                "tombs_of_amascut":900,"phosanis_nightmare":500}
        self.assertEqual(kc_qualification(values),(200,"200+ total raid KC"))

    def test_alternative_needs_100_and_a_cape_or_quiver(self):
        self.assertEqual(kc_qualification({"theatre_of_blood":100,"tzkal_zuk":1}),
                         (100,"100+ raid KC + Inferno/Colosseum"))
        self.assertEqual(kc_qualification({"theatre_of_blood":100,"sol_heredit":1}),
                         (100,"100+ raid KC + Inferno/Colosseum"))
        self.assertEqual(kc_qualification({"theatre_of_blood":99,"tzkal_zuk":1}),(99,None))
        self.assertEqual(kc_qualification({"theatre_of_blood":100,"tzkal_zuk":None}),(100,None))

    def test_unknown_or_negative_values_never_create_false_qualification(self):
        self.assertEqual(kc_qualification({"chambers_of_xeric":-1,"theatre_of_blood":None,
                                           "the_fractured_archive":True}),(0,None))

    def test_shared_rpp_display_format_and_unknown_data(self):
        values={"chambers_of_xeric":2,"chambers_of_xeric_challenge_mode":0,
                "theatre_of_blood":0,"theatre_of_blood_hard_mode":0,
                "tombs_of_amascut_expert":36,"the_fractured_archive":0,
                "the_corrupted_gauntlet":7,"yama":1}
        tasks={"data":[{"index":i,"name":n,"monster":m,"completed":False,
                        "exempt":False} for i,n,m in RPP_CA]}
        fields=rpp_display_fields(values,rpp_progress(values,tasks),("Medium",274))
        self.assertEqual(fields[0][0],"Raid KC - 38")
        self.assertNotIn("total",fields[0][1])
        self.assertIn("Medium Tier CA - 274 points",fields[2][1])
        self.assertIn("Required CAs: **0/8**",fields[2][1])
        self.assertIn(check()+" Expert ToA: 36/10",fields[1][1])
        self.assertIn(STATUS_X+" Yama: 1/10",fields[1][1])
        self.assertIn(STATUS_WARNING+" Corrupted Gauntlet: 7/5",fields[1][1])
        partial=rpp_display_fields({"theatre_of_blood":0},rpp_progress({},None),None)
        self.assertEqual(partial[0][0],"Raid KC - 0 confirmed (partial)")
        self.assertIn(STATUS_WARNING,partial[2][1])
        self.assertIn("confirmed (partial)",partial[2][1])

    def test_trial_deadline_depends_on_pathway_and_verified_start(self):
        et=ZoneInfo("America/New_York")
        started=dt.datetime(2026,1,31,12,tzinfo=et)
        self.assertEqual(trial_deadline(started,"raidtrial"),dt.datetime(2026,2,14,12,tzinfo=et))
        for path in ("kc","rpp"):
            self.assertEqual(trial_deadline(started,path),dt.datetime(2026,2,28,12,tzinfo=et))
        self.assertIsNone(trial_deadline(started,None))
        self.assertIsNone(trial_deadline(None,"raidtrial"))

    def test_report_schedule_sunday_and_thursday_at_two_eastern(self):
        et=ZoneInfo("America/New_York")
        for day in (29,):
            self.assertFalse(due(dt.datetime(2026,11,day,13,59,tzinfo=et)))
            self.assertTrue(due(dt.datetime(2026,11,day,14,0,tzinfo=et)))
        self.assertFalse(due(dt.datetime(2026,11,30,17,0,tzinfo=et)))
        self.assertTrue(due(dt.datetime(2026,12,3,14,0,tzinfo=et)))
        self.assertFalse(due(dt.datetime(2027,7,4,17,59,tzinfo=dt.timezone.utc)))
        self.assertTrue(due(dt.datetime(2027,7,4,18,0,tzinfo=dt.timezone.utc)))

    def test_consolidated_eligibility_requires_fresh_data_and_correct_pathway(self):
        now=dt.datetime(2026,11,29,19,tzinfo=dt.timezone.utc)
        payload={"snapshot":now.isoformat(),"values":{"theatre_of_blood":200}}
        self.assertIn("KC requirements met",kc_eligibility_text("kc",payload,now))
        self.assertIn(REVIEW_LINK,kc_eligibility_text("kc",payload,now))
        self.assertIn("RPP is not automatically complete",kc_eligibility_text("rpp",payload,now))
        self.assertIsNone(kc_eligibility_text("raidtrial",payload,now))
        self.assertIsNone(kc_eligibility_text(None,payload,now))
        self.assertIsNone(kc_eligibility_text("kc",payload,now+dt.timedelta(days=8)))
        self.assertIsNone(kc_eligibility_text("kc",None,now))
        payload["values"]["theatre_of_blood"]=199
        self.assertIsNone(kc_eligibility_text("kc",payload,now))
        payload["values"]={"theatre_of_blood":100,"tzkal_zuk":1}
        self.assertIn("100+ raid KC",kc_eligibility_text("kc",payload,now))

    def test_review_link_for_vouches_and_verified_rpp_benchmarks(self):
        self.assertIsNone(raidtrial_review_text(2))
        self.assertIn(REVIEW_LINK,raidtrial_review_text(3))
        now=dt.datetime(2026,11,29,19,tzinfo=dt.timezone.utc)
        payload={"snapshot":now.isoformat(),"values":{}}
        progress={"ca_total":1,"ca":[{"status":"complete"}],"kc":[{"status":"baseline_met"}]}
        self.assertIn(REVIEW_LINK,rpp_review_text(progress,payload,now))
        self.assertIsNone(rpp_review_text(progress,payload,now+dt.timedelta(days=8)))
        progress["kc"][0]["status"]="baseline_range_review"
        self.assertIsNone(rpp_review_text(progress,payload,now))
        progress["kc"][0]["status"]="baseline_met"
        progress["ca"][0]["status"]="unverified"
        self.assertIsNone(rpp_review_text(progress,payload,now))

    def test_membership_link_is_inline_and_general_link_removed(self):
        original=f"**<@123>**\n🟩 **200/200 raid KC**\n{OLD_REVIEW_LINK}\n-# 4 days left\n\n**<@456>**\n⬛ **10/200 raid KC**\n\n[**Apply for Membership**]({LINK})\n-# November 29, 2026"
        styled=place_membership_links(original)
        self.assertIn(f"**<@123>** • {REVIEW_LINK}\n",styled)
        self.assertIn("**<@456>**\n⬛",styled)
        self.assertEqual(styled.count(REVIEW_LINK),1)
        self.assertNotIn(OLD_REVIEW_LINK,styled)
        self.assertNotIn("[**Apply for Membership**]",styled)
        self.assertEqual(place_membership_links(styled),styled)

if __name__=="__main__":
    unittest.main()
