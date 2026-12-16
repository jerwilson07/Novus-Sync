import sqlite3
import unittest
from datetime import datetime,timezone,timedelta
from cp_trial_window_evidence import trial_window_evidence
from novus_roles import GUILD_ID
from trial_lifecycle import stamp
from trial_policy import trial_deadline

class TrialWindowAuditTests(unittest.TestCase):
    def test_current_role_event_only_and_exact_extension(self):
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE trial_analytics_episodes(episode_id INTEGER,guild_id INTEGER,discord_id INTEGER,wom_id INTEGER,started_at TEXT,entry_source TEXT,ended_at TEXT);
        CREATE TABLE trial_kc_start_dates(episode_id INTEGER,started_at TEXT);
        CREATE TABLE trial_kc_pathways(episode_id INTEGER,pathway TEXT);
        CREATE TABLE trial_deadline_extensions(episode_id INTEGER,base_deadline TEXT,deadline TEXT);""")
        start=datetime(2026,12,10,tzinfo=timezone.utc)
        now=start+timedelta(days=2)
        db.execute("INSERT INTO trial_analytics_episodes VALUES(1,?,10,20,?,'role_event',NULL)",(GUILD_ID,stamp(start)))
        db.execute("INSERT INTO trial_kc_pathways VALUES(1,'raidtrial')")
        base=trial_deadline(start,"raidtrial")
        self.assertEqual(trial_window_evidence(db.cursor(),10,20,now)["trial_started_at"],stamp(start))
        db.execute("INSERT INTO trial_deadline_extensions VALUES(1,?,?)",(stamp(base),stamp(base+timedelta(days=3))))
        self.assertEqual(trial_window_evidence(db.cursor(),10,20,now)["trial_deadline"],stamp(base+timedelta(days=3)))
        self.assertEqual(trial_window_evidence(db.cursor(),10,21,now),{})
        db.execute("UPDATE trial_analytics_episodes SET entry_source='late'")
        self.assertEqual(trial_window_evidence(db.cursor(),10,20,now),{})

    def test_override_never_backdates_cp_and_duplicate_episodes_fail_closed(self):
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE trial_analytics_episodes(episode_id INTEGER,guild_id INTEGER,discord_id INTEGER,wom_id INTEGER,started_at TEXT,entry_source TEXT,ended_at TEXT);
        CREATE TABLE trial_kc_start_dates(episode_id INTEGER,started_at TEXT);
        CREATE TABLE trial_kc_pathways(episode_id INTEGER,pathway TEXT);
        CREATE TABLE trial_deadline_extensions(episode_id INTEGER,base_deadline TEXT,deadline TEXT);""")
        start=datetime(2026,12,10,tzinfo=timezone.utc)
        now=start+timedelta(days=2)
        override=start-timedelta(days=3)
        db.execute("INSERT INTO trial_analytics_episodes VALUES(1,?,10,20,?,'role_event',NULL)",(GUILD_ID,stamp(start)))
        db.execute("INSERT INTO trial_kc_pathways VALUES(1,'raidtrial')")
        db.execute("INSERT INTO trial_kc_start_dates VALUES(1,?)",(stamp(override),))
        self.assertEqual(trial_window_evidence(db.cursor(),10,20,now),{
            "trial_episode_id":1,"trial_started_at":stamp(start),"trial_deadline":stamp(trial_deadline(override,"raidtrial"))})
        self.assertEqual(trial_window_evidence(db.cursor(),10,20,trial_deadline(override,"raidtrial")),{})
        db.execute("INSERT INTO trial_analytics_episodes VALUES(2,?,10,20,?,'role_event',NULL)",(GUILD_ID,stamp(start)))
        self.assertEqual(trial_window_evidence(db.cursor(),10,20,now),{})
        db.execute("UPDATE trial_analytics_episodes SET ended_at=?",(stamp(now),))
        self.assertEqual(trial_window_evidence(db.cursor(),10,20,now),{})
