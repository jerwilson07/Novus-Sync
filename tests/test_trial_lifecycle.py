import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import trial_lifecycle as store

UTC=dt.timezone.utc

class TrialLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.patch=patch.object(store,"DB",str(Path(self.temp.name)/"test.db"))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        store.init()
        self.deadline=dt.datetime(2026,12,1,12,tzinfo=UTC)
        self.row=store.ensure_event(1,123,"raidtrial",self.deadline)

    def test_extension_keeps_original_episode_and_is_not_repeatable(self):
        now=self.deadline+dt.timedelta(hours=2)
        new=store.extend(self.row,self.deadline,now,3,456)
        self.assertEqual(new,now+dt.timedelta(days=3))
        self.assertEqual(store.effective_deadline(1,self.deadline),new)
        self.assertEqual(store.effective_deadline(2,self.deadline),self.deadline)
        self.assertEqual(store.effective_deadline(1,self.deadline+dt.timedelta(days=1)),self.deadline+dt.timedelta(days=1))
        self.assertEqual(store.event(1,self.deadline)["decision"],"extended")
        self.assertEqual(store.event(1,self.deadline)["actor"],456)
        with self.assertRaises(ValueError):
            store.extend(self.row,self.deadline,now,7,789)
        self.assertEqual(store.ensure_event(1,123,"raidtrial",new)["decision"],None)

    def test_deliveries_survive_reinitialization(self):
        store.patch(self.row,reminder="sent",expired_dm="blocked",staff_message=42)
        store.init()
        saved=store.by_message(42)
        self.assertEqual(saved["reminder"],"sent")
        self.assertEqual(saved["expired_dm"],"blocked")
        self.assertEqual(store.ensure_event(1,123,"raidtrial",self.deadline)["staff_message"],42)

    def test_dirty_generation_prevents_lost_updates(self):
        store.mark_dirty()
        first=store.pending_refresh()
        store.mark_dirty()
        store.clear_refresh(first)
        self.assertIsNotNone(store.pending_refresh())
        store.clear_refresh(store.pending_refresh())
        self.assertIsNone(store.pending_refresh())

    def test_extension_options(self):
        with self.assertRaises(ValueError):
            store.extension_deadline(self.deadline,self.deadline,1)
        self.assertEqual(store.extension_deadline(self.deadline,self.deadline,7),self.deadline+dt.timedelta(days=7))

if __name__=="__main__":
    unittest.main()


class ConclusionPresentationTests(TrialLifecycleTests):
    def test_final_response_and_notice_text(self):
        from cogs.trial_lifecycle_cog import conclusion_response, conclusion_summary
        req={"response":None,"state":"sent"}
        self.assertEqual(conclusion_response(req),"No response received before conclusion.")
        self.assertIn("requirements not met",conclusion_summary({"member_id":123,"eligible":0},req))
        self.assertIn("no response",conclusion_summary({"member_id":123,"eligible":0},req))
        self.assertNotIn("requirements not met",conclusion_summary({"member_id":123,"eligible":None},req))
        self.assertNotIn("no response",conclusion_summary({"member_id":123,"eligible":0},{"response":None,"state":"blocked"}))
        self.assertEqual(conclusion_response({"response":"Request Extension","state":"sent"}),"Request Extension • Review closed.")

    def test_scoped_conclusion_and_durable_notice(self):
        store.patch(self.row,decision="concluded",actor=456,staff_message=42)
        self.assertIsNone(store.concluded_review(123,456,self.deadline,self.deadline+dt.timedelta(minutes=1)))
        row=store.ensure_event(2,123,"kc",self.deadline)
        store.patch(row,decision="concluded",actor=456,staff_message=43)
        self.assertEqual(store.concluded_review(123,456,self.deadline,self.deadline+dt.timedelta(minutes=1))["staff_message"],43)
        self.assertIsNone(store.concluded_review(123,789,self.deadline,self.deadline+dt.timedelta(minutes=1)))
        store.record_conclusion_notice(43,99)
        store.record_conclusion_notice(43,100)
        self.assertEqual(store.conclusion_notice(43),99)


    def test_conclusion_reason_persists_and_fallback_uses_recorded_facts(self):
        from cogs.trial_lifecycle_cog import conclusion_reason
        store.patch(self.row,eligible=0,conclusion_reason="Trial requirements not completed.")
        store.init()
        saved=store.event(1,self.deadline)
        self.assertEqual(conclusion_reason(saved,None),"Trial requirements not completed.")
        store.patch(saved,conclusion_reason=None)
        saved=store.event(1,self.deadline)
        self.assertIn("requirements",conclusion_reason(saved,{"state":"sent","response":None}))
        self.assertIn("No response",conclusion_reason(saved,{"state":"sent","response":None}))
        self.assertNotIn("No response",conclusion_reason(saved,{"state":"blocked","response":None}))
        store.patch(saved,eligible=None)
        self.assertIn("clarification",conclusion_reason(store.event(1,self.deadline),None))
