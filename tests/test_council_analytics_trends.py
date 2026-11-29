import json
import unittest
from cogs.council_analytics_cog import monthly_series, observed_rate, render_dashboards, raid_family_gains, runeprofile_metrics, rank_correlation, reporting_rank, report_rank_pairs
from types import SimpleNamespace

class CouncilTrendTests(unittest.TestCase):
    def test_report_rank_labels_use_actual_roles(self):
        def member(*roles):
            return SimpleNamespace(roles=[SimpleNamespace(id=i,name=n) for i,n in roles])
        self.assertEqual(reporting_rank(member((1534651761246212238,"Member"),(1532834507705684170,"Renamed Squire"))),"squire")
        self.assertEqual(reporting_rank(member((1,"Member"),(1532829195657285843,"Founder"))),"founder")
        self.assertEqual(reporting_rank(member((1,"Member"),(1532830356875513906,"Renamed staff role"))),"council")
        self.assertEqual(reporting_rank(member((1,"Member"))),"member")
        pairs=report_rank_pairs({"squire":2,"founder":1,"member":1,"unranked":7})
        self.assertIn(("Founder",1),pairs)
        self.assertIn(("Member",1),pairs)
        self.assertNotIn(("Unranked",7),pairs)
        self.assertEqual(sum(count for _,count in pairs),4)

    def test_calendar_gaps_and_lifetime_exclusion(self):
        rows=[("2026-11",json.dumps({"full":120,"approval_hours":None})),
              ("lifetime-baseline-2026",json.dumps({"full":999})),
              ("2027-01","{}")]
        result=monthly_series(rows,"2027-02",{"full":130})
        self.assertEqual([m for m,_ in result],["2026-11","2026-12","2027-01","2027-02"])
        self.assertEqual(result[1][1],{})
        self.assertEqual(result[-1][1]["full"],130)
        self.assertIsNone(result[0][1]["approval_hours"])

    def test_raid_families_include_hard_variants(self):
        values={"chambers_of_xeric":10,"chambers_of_xeric_challenge_mode":3,
                "theatre_of_blood":8,"theatre_of_blood_hard_mode":2,
                "tombs_of_amascut":5,"tombs_of_amascut_expert":7,
                "the_fractured_archive":0}
        self.assertEqual(raid_family_gains(values,set(values)),{"CoX":13,"TFA":0,"ToB":10,"ToA":12})
        self.assertEqual(raid_family_gains(values,{"theatre_of_blood_hard_mode"}),
                         {"CoX":None,"TFA":None,"ToB":2,"ToA":None})

    def test_zero_is_not_missing(self):
        self.assertEqual(observed_rate(0,10),0)
        self.assertIsNone(observed_rate(0,0))
        self.assertEqual(observed_rate(9,10),90)

    def test_runeprofile_matched_main_and_deltas(self):
        import datetime as dt
        start=dt.datetime(2026,11,1,tzinfo=dt.timezone.utc)
        end=dt.datetime(2026,11,28,tzinfo=dt.timezone.utc)
        rows=[(1,"main","2026-11-25T00:00:00+00:00",None,"Hard",500,100,1000,"tracked",80),
              (1,"main","2026-11-28T00:00:00+00:00",None,"Elite",600,105,1000,"tracked",90),
              (2,"alt","2026-11-28T00:00:00+00:00",None,"Master",1000,300,1000,"tracked",200),
              (3,"unknown","2026-11-28T00:00:00+00:00",None,None,None,10,1000,"ca_unverified",None)]
        result=runeprofile_metrics(rows,{1:10,3:30},{1:20,2:1000},{1,2,3},start,end)
        self.assertEqual(result["ca_count"],1)
        self.assertEqual(result["paired"],1)
        self.assertEqual(result["ca_delta"],100)
        self.assertEqual(result["task_delta"],10)
        self.assertEqual(result["clog_delta"],5)
        self.assertEqual(result["tier_advances"],1)
        self.assertEqual(result["tier_activity"]["Elite"]["median_kc"],20)
        self.assertIsNone(result["rho"])
        self.assertAlmostEqual(rank_correlation([(i,i*2) for i in range(10)]),1)
    def test_monthly_and_lifetime_dashboards(self):
        metrics={"full":124,"pvm_engagement_rate":90,"raid_kc":250,
                 "new_retention_30":75,"new_retention_60":None}
        d={"period":"Nov 2026","lifetime":False,"full":124,"trial":4,"wom":137,
           "linked":123,"tenures":[50,90],"wom_joins":2,"wom_leaves":1,"wom_complete":True,
           "retention":None,"opened":3,"approved":2,"complete":False,"unknown_apps":0,
           "active":4,"passed":1,"other":0,"unknown":0,"departed":0,"ranks":{},
           "raids":{"CoX":100,"ToB":150},"bosses":{},"covered":123,"engaged":110,
           "measured":123,"unmeasured":1,"owners":137,"first":{},"promotions":{},
           "prior":None,"metrics":metrics,"trend":[("2026-11",metrics),("2026-12",{}),("2027-01",metrics)]}
        for lifetime,count in [(False,5),(True,3)]:
            d["lifetime"]=lifetime
            images=render_dashboards(d)
            self.assertEqual(len(images),count)
            for name,image in images:
                self.assertEqual(image.read(8),b"\x89PNG\r\n\x1a\n")
                image.close()

if __name__=="__main__":
    unittest.main()
