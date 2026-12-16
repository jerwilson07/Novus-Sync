import datetime as dt
import sqlite3
import tempfile
import unittest
from pathlib import Path
from ranking_competition_source import published_claims,verified_result

class CompetitionSourceTests(unittest.TestCase):
    def setUp(self):
        self.now=dt.datetime(2026,12,14,15,tzinfo=dt.timezone.utc)
        self.end=self.now-dt.timedelta(hours=1)
        self.claim={"competition_id":42,"kind":"BOTW","title":"Novus BOTW",
                    "end_at":self.end.isoformat(),"player_id":1,"gain":50,"rsn":"Main","dm_state":"sent"}
        def participant(wid,name,gain):
            return {"playerId":wid,"player":{"id":wid,"username":name},
                    "deltas":[{"metric":"zulrah","values":{"gained":gain}}]}
        self.detail={"id":42,"groupId":25802,"type":"classic","title":"Novus BOTW",
                     "endsAt":self.end.isoformat(),"metric":"zulrah","participantCount":3,
                     "participations":[participant(1,"Main",50),participant(2,"Alt",25),participant(3,"Zero",0)]}

    def test_full_final_result_matches_published_winner(self):
        result=verified_result(self.claim,self.detail,now=self.now)
        self.assertEqual(result["participants"],[[1,50],[2,25]])
        self.assertEqual(result["winner_wom_ids"],[1])
        self.assertEqual(result["participant_count"],3)
        self.detail["participations"][1]["deltas"][0]["values"]["gained"]=50
        with self.assertRaises(ValueError):
            verified_result(self.claim,self.detail,now=self.now)

    def test_partial_or_ambiguous_results_held(self):
        self.detail["participantCount"]=4
        with self.assertRaises(ValueError):
            verified_result(self.claim,self.detail,now=self.now)
        self.detail["participantCount"]=3
        self.detail["participations"][2]["playerId"]=2
        with self.assertRaises(ValueError):
            verified_result(self.claim,self.detail,now=self.now)

    def test_only_published_postlaunch_claims_exported(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"weekly.sqlite3"
            with sqlite3.connect(path) as db:
                db.executescript("""CREATE TABLE weekly_prize_claims(competition_id INTEGER,dm_state TEXT,end_at TEXT);
                    CREATE TABLE weekly_winner_announcements(boss_id INTEGER,raid_id INTEGER,state TEXT,message_id INTEGER);""")
                db.executemany("INSERT INTO weekly_prize_claims VALUES (?,?,?)",
                    [(42,"sent",self.end.isoformat()),(43,"ready",self.end.isoformat()),
                     (44,"sent",(self.end-dt.timedelta(days=14)).isoformat())])
                db.executemany("INSERT INTO weekly_winner_announcements VALUES (?,?,?,?)",
                    [(42,43,"sent",100),(44,45,"sent",101)])
            rows=published_claims(now=self.now,launch_at=self.now-dt.timedelta(days=7),db_path=path)
            self.assertEqual([r["competition_id"] for r in rows],[42])
