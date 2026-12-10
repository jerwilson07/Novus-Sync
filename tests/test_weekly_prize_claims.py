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
