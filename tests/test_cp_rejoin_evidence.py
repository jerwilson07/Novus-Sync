import datetime as dt
import sqlite3
import unittest
from types import SimpleNamespace as NS
from cp_rejoin_evidence import capture,initialize,GROUP_ID
from tenure_history import initialize_tenure_tables,REJOIN_POLICY_EFFECTIVE
from novus_roles import GUILD_ID,ROLE_IDS

class MemberRejoinEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.c=self.db.cursor()
        for t in ("links","alt_links"):
            self.c.execute(f"CREATE TABLE {t}(guild_id INTEGER,discord_id INTEGER,wom_id INTEGER,rsn TEXT)")
        initialize_tenure_tables(self.c)
        initialize(self.c)
        self.c.execute("INSERT INTO links VALUES (?,?,?,?)",(GUILD_ID,10,101,"Main"))
        member=NS(bot=False,roles=[NS(id=ROLE_IDS[name]) for name in ("member","verified")])
        self.guild=NS(id=GUILD_ID,chunked=True,get_member=lambda did:member if did==10 else None)
        self.group={"id":GROUP_ID,"memberCount":1,"memberships":[{"player":{"id":101,"username":"Main"}}]}
        self.start=REJOIN_POLICY_EFFECTIVE
    def scan(self,hours=0):
        return capture(self.c,self.guild,self.group,now=self.start+dt.timedelta(hours=hours))
    def episode(self,left,join,wid=101):
        self.c.execute("INSERT INTO tenure_rejoin_episodes VALUES (?,?,?,?,?)",(
            GUILD_ID,GROUP_ID,wid,(self.start+dt.timedelta(hours=left)).isoformat(),
            (self.start+dt.timedelta(hours=join)).isoformat()))
    def receipts(self):
        return self.c.execute("SELECT COUNT(*) FROM cp_member_rejoin_evidence").fetchone()[0]
    def test_current_binding_and_name_change_capture_repeat(self):
        self.scan()
        self.episode(1,2)
        self.c.execute("UPDATE links SET rsn='Renamed' WHERE discord_id=10")
        self.assertEqual(self.scan(3),{"captured":1,"held":0})
        self.assertEqual(self.scan(4)["captured"],0)
        self.episode(5,6)
        self.assertEqual(self.scan(7)["captured"],1)
        self.assertEqual(self.receipts(),2)
    def test_missing_predeparture_binding_holds(self):
        self.episode(1,2)
        self.assertEqual(self.scan(3)["held"],1)
        self.assertEqual(self.receipts(),0)
    def test_alt_mutation_even_if_removed_before_poll_holds(self):
        self.scan()
        self.c.execute("INSERT INTO alt_links VALUES (?,?,?,?)",(GUILD_ID,10,102,"Alt"))
        self.c.execute("DELETE FROM alt_links WHERE wom_id=102")
        self.episode(1,2)
        self.assertEqual(self.scan(3)["held"],1)
        self.assertEqual(self.receipts(),0)
    def test_multi_account_no_unverified_member_reset(self):
        self.c.execute("INSERT INTO alt_links VALUES (?,?,?,?)",(GUILD_ID,10,102,"Alt"))
        self.scan()
        self.episode(1,2)
        self.assertEqual(self.scan(3)["held"],1)
        self.assertEqual(self.receipts(),0)
    def test_bad_roster_and_no_episode_never_reset(self):
        self.scan()
        self.group["memberCount"]=2
        self.assertEqual(self.scan(1)["captured"],0)
        self.assertEqual(self.receipts(),0)
    def test_overlapping_verified_accounts_prove_member_wide_window(self):
        self.c.execute("INSERT INTO alt_links VALUES (?,?,?,?)",(GUILD_ID,10,102,"Alt"))
        self.scan()
        self.episode(1,6,101)
        self.episode(2,4,102)
        self.assertEqual(self.scan(7),{"captured":1,"held":0})
        row=self.c.execute("SELECT departed_at,rejoined_at FROM cp_member_rejoin_evidence").fetchone()
        self.assertEqual(tuple(dt.datetime.fromisoformat(v) for v in row),
            (self.start+dt.timedelta(hours=2),self.start+dt.timedelta(hours=4)))
    def test_alt_only_departure_does_not_consume_grace_when_main_stays(self):
        self.c.execute("INSERT INTO alt_links VALUES (?,?,?,?)",(GUILD_ID,10,102,"Alt"))
        self.scan()
        self.episode(1,2,102)
        self.c.execute("INSERT INTO tenure_observed VALUES (?,?,?,?,?,?)",(
            GUILD_ID,GROUP_ID,101,self.start.isoformat(),
            (self.start+dt.timedelta(hours=4)).isoformat(),None))
        self.assertEqual(self.scan(4),{"captured":0,"held":0})
        self.assertEqual(self.receipts(),0)
