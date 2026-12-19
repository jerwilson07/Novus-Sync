import unittest
from datetime import datetime,timezone
from types import SimpleNamespace as Obj
from unittest.mock import Mock
from novus_roles import ROLE_IDS,GUILD_ID
from ranking_rank_evidence import build_rank_evidence,completed_months

class RankEvidenceTests(unittest.TestCase):
    def test_calendar_month_clamp(self):
        start=datetime(2026,1,31,12,tzinfo=timezone.utc)
        self.assertEqual(completed_months(start,datetime(2026,2,28,20,tzinfo=timezone.utc)),1)
        self.assertEqual(completed_months(start,datetime(2026,2,27,20,tzinfo=timezone.utc)),0)

    def test_linked_tenure_not_added_and_trial_not_inferred(self):
        now=datetime(2026,12,14,15,tzinfo=timezone.utc)
        def member(*names):
            return Obj(bot=False,roles=[Obj(id=ROLE_IDS[name]) for name in names])
        members={10:member("member","paladin","master"),20:member("trial member")}
        guild=Obj(id=GUILD_ID,get_member=members.get)
        snapshot={"guild_id":GUILD_ID,"group_id":25802,"generated_at":int(now.timestamp()),
                  "active_discord_ids":[10],"trial_discord_ids":[20],
                  "links":[{"discord_id":10,"wom_id":1},{"discord_id":10,"wom_id":2},
                           {"discord_id":20,"wom_id":3}]}
        def account(wid,year,month):
            return {"player_id":wid,"expected_rank":"paladin",
                    "effective_joined_at":datetime(year,month,14,12,tzinfo=timezone.utc)}
        tasks=Obj(get_linked_account_tenures=Mock(return_value=[account(1,2025,12),account(2,2025,6),account(99,2020,1)]))
        rows=build_rank_evidence(snapshot,guild,{"memberships":[]},tasks,Obj())
        self.assertEqual(rows,[{"discord_id":10,"current_rank":"paladin","completed_months":18,"held_skill_ranks":["master"],"effective_tenure_date":"2025-06-14"},
                               {"discord_id":20,"current_rank":None,"completed_months":None,"held_skill_ranks":[]}])
        tasks.get_linked_account_tenures.assert_called_once()
        members[10]=member("member","paladin","knight")
        self.assertIsNone(build_rank_evidence(snapshot,guild,{"memberships":[]},tasks,Obj())[0]["current_rank"])
        members[10]=member("clan friend","member")
        with self.assertRaises(ValueError):
            build_rank_evidence(snapshot,guild,{"memberships":[]},tasks,Obj())


    def test_trial_timing_uses_verified_episode_not_late_observation(self):
        from ranking_rank_evidence import trial_evidence
        import sqlite3
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE trial_analytics_episodes(episode_id INTEGER,guild_id INTEGER,discord_id INTEGER,wom_id INTEGER,started_at TEXT,entry_source TEXT,ended_at TEXT);
        CREATE TABLE trial_kc_start_dates(episode_id INTEGER,started_at TEXT);
        CREATE TABLE trial_kc_pathways(episode_id INTEGER,pathway TEXT);""")
        db.execute("INSERT INTO trial_analytics_episodes VALUES (1,?,20,3,'2026-11-14T15:00:00+00:00','late',NULL)",(GUILD_ID,))
        db.execute("INSERT INTO trial_kc_pathways VALUES (1,'raidtrial')")
        now=datetime(2026,12,14,16,tzinfo=timezone.utc)
        self.assertEqual(trial_evidence(db.cursor(),20,3,now),(None,"raid_trial"))
        db.execute("INSERT INTO trial_kc_start_dates VALUES (1,'2026-11-14T15:00:00+00:00')")
        self.assertEqual(trial_evidence(db.cursor(),20,3,now),(1,"raid_trial"))
        self.assertEqual(trial_evidence(db.cursor(),20,99,now),(None,None))

    def test_ca_requires_current_day_tracked_matching_primary(self):
        from ranking_rank_evidence import ca_evidence
        import sqlite3
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE runeprofile_snapshots(wom_id INTEGER,rsn TEXT,tier TEXT,points INTEGER,checked_at TEXT,status TEXT)")
        db.execute("INSERT INTO runeprofile_snapshots VALUES(1,'Main','Master',1800,'2026-12-14T14:00:00+00:00','tracked')")
        now=datetime(2026,12,14,15,tzinfo=timezone.utc)
        self.assertEqual(ca_evidence(db.cursor(),1,"main",now),"master")
        self.assertIsNone(ca_evidence(db.cursor(),1,"Different",now))
        self.assertIsNone(ca_evidence(db.cursor(),2,"Main",now))
        db.execute("UPDATE runeprofile_snapshots SET checked_at='2026-12-13T14:00:00+00:00'")
        self.assertIsNone(ca_evidence(db.cursor(),1,"main",now))


    def test_prestige_raid_kc_same_account_and_freshness(self):
        from ranking_rank_evidence import prestige_kc_evidence
        now=datetime(2026,12,14,15,tzinfo=timezone.utc)
        profile={"id":1,"username":"Main","latestSnapshot":{
            "createdAt":"2026-12-13T14:00:00Z","data":{"bosses":{
                "chambers_of_xeric_challenge_mode":{"kills":50},
                "theatre_of_blood_hard_mode":{"kills":25},
                "tombs_of_amascut_expert":{"kills":0},
                "the_fractured_archive":{"kills":-1}}}}}
        self.assertEqual(prestige_kc_evidence(profile,1,"main",now),
                         {"cox_cm":50,"tob_hm":25,"toa_expert":0,"tfa":None})
        self.assertIsNone(prestige_kc_evidence(profile,2,"main",now))
        self.assertIsNone(prestige_kc_evidence(profile,1,"other",now))
        profile["latestSnapshot"]["createdAt"]="2026-12-01T14:00:00Z"
        self.assertIsNone(prestige_kc_evidence(profile,1,"main",now))

    def test_trial_cp_window_is_role_scoped_and_respects_matching_extension(self):
        import sqlite3
        from ranking_rank_evidence import trial_window_evidence,rank_trial_window_evidence
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE trial_analytics_episodes(episode_id INTEGER,guild_id INTEGER,discord_id INTEGER,wom_id INTEGER,started_at TEXT,entry_source TEXT,ended_at TEXT);
            CREATE TABLE trial_kc_start_dates(episode_id INTEGER,started_at TEXT);
            CREATE TABLE trial_kc_pathways(episode_id INTEGER,pathway TEXT);
            CREATE TABLE trial_deadline_extensions(episode_id INTEGER,base_deadline TEXT,deadline TEXT);""")
        db.execute("INSERT INTO trial_analytics_episodes VALUES(1,?,20,3,'2026-12-10T15:00:00+00:00','role_event',NULL)",(GUILD_ID,))
        db.execute("INSERT INTO trial_kc_pathways VALUES(1,'raidtrial')")
        db.execute("INSERT INTO trial_kc_start_dates VALUES(1,'2026-12-08T15:00:00+00:00')")
        now=datetime(2026,12,14,16,tzinfo=timezone.utc)
        expected={"trial_episode_id":1,"trial_started_at":"2026-12-10T15:00:00+00:00",
                  "trial_deadline":"2026-12-22T15:00:00+00:00"}
        self.assertEqual(trial_window_evidence(db.cursor(),20,3,now),expected)
        db.execute("INSERT INTO trial_deadline_extensions VALUES(1,'2026-12-22T15:00:00+00:00','2026-12-29T15:00:00+00:00')")
        expected["trial_deadline"]="2026-12-29T15:00:00+00:00"
        self.assertEqual(trial_window_evidence(db.cursor(),20,3,now),expected)
        self.assertEqual(trial_window_evidence(db.cursor(),20,99,now),{})
        expired=datetime(2026,12,29,15,tzinfo=timezone.utc)
        self.assertEqual(trial_window_evidence(db.cursor(),20,3,expired),{})
        self.assertEqual(rank_trial_window_evidence(db.cursor(),20,3,expired),{
            "trial_review_episode_id":1,"trial_review_started_at":expected["trial_started_at"],
            "trial_review_deadline":expected["trial_deadline"]})
        self.assertEqual(rank_trial_window_evidence(db.cursor(),20,99,expired),{})
        self.assertEqual(rank_trial_window_evidence(db.cursor(),20,3,now),expected)
        db.execute("UPDATE trial_analytics_episodes SET entry_source='late'")
        self.assertEqual(trial_window_evidence(db.cursor(),20,3,now),{})
        db.execute("UPDATE trial_analytics_episodes SET entry_source='role_event',ended_at='2026-12-13T15:00:00+00:00'")
        self.assertEqual(trial_window_evidence(db.cursor(),20,3,now),{})
