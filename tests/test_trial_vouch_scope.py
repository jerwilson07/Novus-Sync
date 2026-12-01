"""Regression checks for current-episode vouches and non-destructive migration."""
import datetime as dt
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import closing

from cogs import vouches_cog as v
from trial_policy import trial_deadline, REQUIRED_VOUCHES

UTC=dt.timezone.utc

class ScopedVouchTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path=str(Path(tmp.name)/"vouches.db")
        override=patch.object(v,"DB_FILE",path)
        override.start()
        self.addCleanup(override.stop)
        self.path=path
        self.start=dt.datetime(2026,11,1,tzinfo=UTC)
        self.end=trial_deadline(self.start,"raidtrial")
        self.window=(1,self.start,self.end)
        with closing(sqlite3.connect(path)) as c,c:
            c.execute("""CREATE TABLE trial_vouches(
                guild_id INTEGER,trial_member_id INTEGER,voucher_id INTEGER,
                submitted_by_id INTEGER,comment TEXT,created_at TEXT,
                PRIMARY KEY(guild_id,trial_member_id,voucher_id))""")
            c.execute("INSERT INTO trial_vouches VALUES (1,2,3,3,'old',?)",((self.start-dt.timedelta(days=30)).isoformat(),))
            c.execute("INSERT INTO trial_vouches VALUES (1,2,4,4,'current',?)",((self.start+dt.timedelta(days=1)).isoformat(),))
            c.execute("""CREATE TABLE trial_analytics_episodes(
                episode_id INTEGER PRIMARY KEY,guild_id INTEGER,discord_id INTEGER,ended_at TEXT)""")
            c.execute("INSERT INTO trial_analytics_episodes VALUES (1,1,2,NULL)")
        v.init_vouch_tables()

    def test_legacy_history_survives_and_current_records_are_deduplicated(self):
        now=self.start+dt.timedelta(days=2)
        self.assertEqual(len(v.get_vouches(1,2)),2)
        self.assertEqual([x[0] for x in v.get_vouches(1,2,self.window,now)],[4])
        self.assertFalse(v.record_vouch(1,2,4,4,"duplicate",self.window,now))
        self.assertTrue(v.record_vouch(1,2,3,3,"new",self.window,now))
        self.assertEqual(len(v.get_vouches(1,2,self.window,now)),2)
        self.assertEqual(len(v.get_vouches(1,2)),3)
        v.init_vouch_tables()
        self.assertEqual(len(v.get_vouches(1,2)),3)

    def test_deadline_and_extension(self):
        later=self.end+dt.timedelta(days=1)
        self.assertFalse(v.record_vouch(1,2,5,5,"late",self.window,later))
        extended=(1,self.start,self.end+dt.timedelta(days=3))
        self.assertTrue(v.record_vouch(1,2,5,5,"extended",extended,later))
        self.assertEqual(len(v.get_vouches(1,2,self.window,later)),1)
        self.assertEqual(len(v.get_vouches(1,2,extended,later)),2)

    def test_retrial_allows_same_voucher_and_separate_notification(self):
        now=self.start+dt.timedelta(days=2)
        self.assertTrue(v.record_vouch(1,2,3,3,"first",self.window,now))
        v.mark_notified(1,2,self.window)
        new_start=self.end+dt.timedelta(days=5)
        new_window=(2,new_start,trial_deadline(new_start,"raidtrial"))
        with closing(sqlite3.connect(self.path)) as c,c:
            c.execute("UPDATE trial_analytics_episodes SET ended_at=? WHERE episode_id=1",(self.end.isoformat(),))
            c.execute("INSERT INTO trial_analytics_episodes VALUES (2,1,2,NULL)")
        self.assertFalse(v.record_vouch(1,2,6,6,"closed",self.window,now))
        self.assertTrue(v.record_vouch(1,2,3,3,"second",new_window,new_start))
        self.assertEqual([r[0] for r in v.get_vouches(1,2,new_window,new_start)],[3])
        self.assertFalse(v.has_been_notified(1,2,new_window))
        self.assertTrue(v.has_been_notified(1,2,self.window))
        self.assertEqual(REQUIRED_VOUCHES,3)

if __name__=="__main__":
    unittest.main()
