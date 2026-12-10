import datetime as dt
import os
import tempfile
import unittest
from unittest.mock import patch
from cogs import weekly_prize_claims as w

def participant(pid, gain, metric="total"):
    return {"playerId": pid, "player":{"id":pid,"username":f"player{pid}"},
            "deltas":[{"metric":metric,"values":{"gained":gain}}]}

class WinnerClaimsTests(unittest.TestCase):
    def test_classification(self):
        row = {"groupId":w.GROUP,"type":"classic","title":"Maggot King - BOTW"}
        self.assertEqual(w.kind(row),"BOTW")
        self.assertEqual(w.kind(dict(row,title="ROTW: TFA/Cox Norms")),"ROTW")
        self.assertIsNone(w.kind(dict(row,groupId=42)))
        self.assertIsNone(w.kind(dict(row,title="Bingo")))
    def test_multi_metric(self):
        row = {"metrics":[{"metric":"chambers_of_xeric"},{"metric":"the_fractured_archive"}],
               "participantCount":2,"participations":[participant(1,12),participant(2,30)]}
        self.assertEqual(w.winning_player(row),(30,2,"player2"))
        row["participations"][0]=participant(1,30)
        self.assertIsNone(w.winning_player(row))
    def test_single_metric_and_incomplete(self):
        row={"metrics":[{"metric":"nex"}],"participantCount":1,
             "participations":[participant(7,10,"nex")]}
        self.assertEqual(w.winning_player(row),(10,7,"player7"))
        row["participantCount"]=2
        with self.assertRaises(ValueError):
            w.winning_player(row)
    def test_state_persists_and_duplicate_guard(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(w,"DB",os.path.join(directory,"test.db")):
            w.initialize()
            now=dt.datetime.now(w.UTC)
            self.assertFalse(w.save_observation(123,"BOTW","BOTW: Nex",now,(10,7,"player7"),55,now))
            self.assertTrue(w.save_observation(123,"BOTW","BOTW: Nex",now,(10,7,"player7"),55,now))
            self.assertTrue(w.update_state(123,"dm_state","pending","sending"))
            self.assertFalse(w.update_state(123,"dm_state","pending","sending"))
            self.assertTrue(w.update_state(123,"ticket_state","none","creating"))
            w.initialize()
            self.assertEqual(w.claim_row(123)["ticket_state"],"creating")
            self.assertFalse(w.update_state(123,"ticket_state","none","creating"))

    def test_selection_catalog_uses_live_boss_keys_and_separates_raids(self):
        metrics = ["phantom_muspah", "chambers_of_xeric", "chambers_of_xeric_challenge_mode",
                   "the_fractured_archive", "tombs_of_amascut_expert", "theatre_of_blood_hard_mode",
                   "future_boss"]
        player = {"latestSnapshot":{"data":{"bosses":{m:{"metric":m,"kills":-1} for m in metrics}}}}
        boss = w.eligible_metrics(player,"BOTW")
        raid = w.eligible_metrics(player,"ROTW")
        self.assertEqual(set(boss),{"phantom_muspah","future_boss"})
        self.assertEqual(set(raid),set(metrics)-set(boss))
        self.assertEqual(w.resolve_metric("CoX CM",raid),"chambers_of_xeric_challenge_mode")
        self.assertEqual(w.resolve_metric("TFA",raid),"the_fractured_archive")
        self.assertEqual(w.resolve_metric("Phantom Muspah",boss),"phantom_muspah")
        self.assertIsNone(w.resolve_metric("TFA",boss))
        self.assertIsNone(w.resolve_metric("Phantom Muspah",raid))
        self.assertIsNone(w.resolve_metric("unknown",boss))
        with self.assertRaises(ValueError):
            w.eligible_metrics({},"BOTW")

    def test_selection_deadline_and_duplicate_guard(self):
        end = w.parse_time("2026-12-11T20:00:00Z")
        self.assertEqual(w.selection_deadline(end).isoformat(),"2026-12-13T12:00:00-05:00")
        summer = w.parse_time("2027-07-09T19:00:00Z")
        self.assertEqual(w.selection_deadline(summer).isoformat(),"2027-07-11T12:00:00-04:00")
        with tempfile.TemporaryDirectory() as directory, patch.object(w,"DB",os.path.join(directory,"test.db")):
            w.initialize()
            self.assertTrue(w.reserve_selection(123,55,"nex",end))
            self.assertFalse(w.reserve_selection(123,55,"zulrah",end))
            w.initialize()
            self.assertEqual(w.selection_row(123)["metric"],"nex")
            w.selection_posted(123,42)
            self.assertEqual(w.selection_row(123)["post_state"],"sent")
            self.assertEqual(w.selection_row(123)["message_id"],42)
