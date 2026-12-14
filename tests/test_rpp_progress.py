import unittest
from rpp_progress import RPP_CA, RPP_KC, ca_progress, rpp_progress, rpp_complete

class RPPTests(unittest.TestCase):
    def test_aggregate_notices_are_versioned_and_recover_current_completion(self):
        from rpp_progress import RPP_ALL_CA_KEY, RPP_REVIEW_KEY, current_completion_notice_keys
        old = current_completion_notice_keys(['allca','review','ca501'], '**8/8 required CAs**')
        self.assertNotIn(RPP_ALL_CA_KEY,old)
        self.assertNotIn(RPP_REVIEW_KEY,old)
        self.assertIn('ca501',old)
        current = current_completion_notice_keys(['allca','review'], '**11/11 required CAs**')
        self.assertIn(RPP_ALL_CA_KEY,current)
        self.assertIn(RPP_REVIEW_KEY,current)

    def test_exact_task_ids_and_identity(self):
        tasks=[{"index":i,"name":n,"monster":m,"completed":True,"exempt":False} for i,n,m in RPP_CA]
        result=rpp_progress({},{"data":tasks})
        self.assertEqual(result["ca_completed"],11)
        self.assertEqual(result["ca_total"],11)
        self.assertEqual({i for i,_,_ in RPP_CA},{651,652,648,500,501,510,509,102,106,606,605})
        self.assertEqual(sum(low for _,_,low,_ in RPP_KC),90)
        self.assertTrue(result["staff_approval_required"])
        self.assertFalse(result["manual_proof_required"])
        tasks[0]["monster"]="Wrong"
        self.assertEqual(ca_progress({"data":tasks})[0]["status"],"unverified")
        tasks[1]["exempt"]=True
        self.assertEqual(ca_progress({"data":tasks})[1]["status"],"exempt_needs_review")

    def test_final_raid_stage_requires_kc_only(self):
        result=rpp_progress({"chambers_of_xeric":5,"theatre_of_blood":5,"tombs_of_amascut_expert":10},None)
        for stage in result["kc"][-3:]:
            self.assertEqual(stage["status"],"baseline_met")
        self.assertFalse(any(item.startswith("Raids:") for item in result["manual_proof_required"]))
        self.assertTrue(result["staff_approval_required"])
        self.assertEqual(len(result["manual_proof_required"]),0)

    def test_missing_and_range_are_not_automatic_passes(self):
        result=rpp_progress({"the_corrupted_gauntlet":7},None)
        self.assertEqual(result["ca_completed"],0)
        self.assertTrue(all(t["status"]=="unverified" for t in result["ca"]))
        self.assertEqual(result["kc"][0]["status"],"unverified")
        self.assertEqual(result["kc"][3]["status"],"baseline_met")
        self.assertEqual(rpp_progress({"the_corrupted_gauntlet":5},None)["kc"][3]["status"],"baseline_met")
        self.assertEqual(rpp_progress({"the_corrupted_gauntlet":4},None)["kc"][3]["status"],"below_baseline")
        self.assertEqual(rpp_progress({"the_corrupted_gauntlet":10},None)["kc"][3]["status"],"baseline_met")

    def test_rpp_completion_requires_all_kc_and_cas_not_video_proof(self):
        tasks=[{"index":i,"name":n,"monster":m,"completed":True,"exempt":False} for i,n,m in RPP_CA]
        values={key:low for _,key,low,_ in RPP_KC}
        self.assertTrue(rpp_complete(rpp_progress(values,{"data":tasks})))
        self.assertFalse(rpp_complete(rpp_progress(values,None)))
        for missing in (501,510,509):
            self.assertFalse(rpp_complete(rpp_progress(values,{"data":[t for t in tasks if t["index"]!=missing]})))
        values["the_corrupted_gauntlet"]=4
        self.assertFalse(rpp_complete(rpp_progress(values,{"data":tasks})))

if __name__=="__main__":
    unittest.main()
