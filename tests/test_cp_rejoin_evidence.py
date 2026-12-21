import datetime as dt
import sqlite3
import unittest
from types import SimpleNamespace as NS
from cp_rejoin_evidence import capture,initialize,GROUP_ID,record_confirmed_departure,grace_due,record_grace_verification,complete_activity_window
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
        member.id=10
        member.guild=self.guild
        self.member=member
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

    def departure(self, events=None, accounts=None, now=4):
        return record_confirmed_departure(self.c,self.member,
            accounts if accounts is not None else [("Main",101)],
            events if events is not None else {101:self.start+dt.timedelta(hours=1)},
            now=self.start+dt.timedelta(hours=now))
    def open_receipts(self):
        return self.c.execute("SELECT COUNT(*) FROM cp_verified_member_departures").fetchone()[0]
    def test_confirmed_departure_before_rejoin_is_idempotent(self):
        self.scan()
        self.assertEqual(self.departure(),"captured")
        self.assertEqual(self.departure(now=5),"duplicate")
        self.assertEqual(self.open_receipts(),1)
        self.assertEqual(self.receipts(),0)
    def test_departure_missing_binding_is_held(self):
        self.assertEqual(self.departure(),"held")
        self.assertEqual(self.open_receipts(),0)
    def test_departure_link_mutation_is_held(self):
        self.scan()
        self.c.execute("INSERT INTO alt_links VALUES (?,?,?,?)",(GUILD_ID,10,102,"Alt"))
        self.c.execute("DELETE FROM alt_links WHERE wom_id=102")
        self.assertEqual(self.departure(),"held")
        self.assertEqual(self.open_receipts(),0)
    def test_departure_duplicate_owner_is_held(self):
        self.scan()
        self.c.execute("INSERT INTO alt_links VALUES (?,?,?,?)",(GUILD_ID,20,101,"Main"))
        self.assertEqual(self.departure(),"held")
        self.assertEqual(self.open_receipts(),0)
    def test_departure_requires_all_accounts_and_last_leave(self):
        self.c.execute("INSERT INTO alt_links VALUES (?,?,?,?)",(GUILD_ID,10,102,"Alt"))
        self.scan()
        accounts=[("Main",101),("Alt",102)]
        self.assertEqual(self.departure(accounts=accounts),"held")
        self.assertEqual(self.departure(accounts=accounts,events={
            101:self.start+dt.timedelta(hours=1),102:self.start+dt.timedelta(hours=2)
        }),"captured")
        row=self.c.execute("SELECT departed_at FROM cp_verified_member_departures").fetchone()
        self.assertEqual(dt.datetime.fromisoformat(row[0]),self.start+dt.timedelta(hours=2))
    def test_departure_future_or_wrong_guild_held(self):
        self.scan()
        self.assertEqual(self.departure(events={101:self.start+dt.timedelta(hours=9)}),"held")
        self.member.guild=NS(id=0)
        self.assertEqual(self.departure(),"held")
        self.assertEqual(self.open_receipts(),0)
    def test_distinct_confirmed_departures_remain_separate(self):
        self.scan()
        self.assertEqual(self.departure(),"captured")
        self.episode(1,2)
        self.scan(3)
        self.assertEqual(self.departure(events={101:self.start+dt.timedelta(hours=5)},now=6),"captured")
        self.assertEqual(self.open_receipts(),2)

    def grace_fixture(self):
        self.scan()
        self.assertEqual(self.departure(),"captured")
        left=self.start+dt.timedelta(hours=1)
        now=self.start+dt.timedelta(hours=50)
        due=grace_due(self.c,now=now)
        self.assertEqual(len(due),1)
        page=[{"groupId":GROUP_ID,"playerId":999,"type":"joined","createdAt":(left+dt.timedelta(hours=2)).isoformat()},
              {"groupId":GROUP_ID,"playerId":101,"type":"left","createdAt":left.isoformat()}]
        return due[0],page,now
    def test_grace_recheck_requires_full_activity_and_fresh_absence(self):
        receipt,page,now=self.grace_fixture()
        self.assertEqual(grace_due(self.c,now=self.start+dt.timedelta(hours=49)),[])
        self.assertEqual(record_grace_verification(self.c,receipt,[("Main",101)],{},[page],now=now),"captured")
        self.assertEqual(grace_due(self.c,now=now),[])
        self.assertEqual(self.receipts(),0)
        self.assertEqual(self.open_receipts(),1)
    def test_grace_recheck_holds_if_activity_incomplete_or_returned(self):
        receipt,page,now=self.grace_fixture()
        self.assertEqual(record_grace_verification(self.c,receipt,[("Main",101)],{},[page[:1]],now=now),"held")
        page[0]["playerId"]=101
        self.assertEqual(record_grace_verification(self.c,receipt,[("Main",101)],{},[page],now=now),"held")
        self.assertEqual(record_grace_verification(self.c,receipt,[("Main",101)],{101:{"player":{"username":"Main"}}},[page],now=now),"held")
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM cp_departure_grace_verifications").fetchone()[0],0)
    def test_grace_recheck_holds_if_link_mutated_or_roster_observed_after_exit(self):
        receipt,page,now=self.grace_fixture()
        self.c.execute("INSERT INTO tenure_observed VALUES (?,?,?,?,?,?)",(GUILD_ID,GROUP_ID,101,
            self.start.isoformat(),(self.start+dt.timedelta(hours=3)).isoformat(),None))
        self.assertEqual(record_grace_verification(self.c,receipt,[("Main",101)],{},[page],now=now),"held")
        self.c.execute("DELETE FROM tenure_observed")
        self.c.execute("INSERT INTO alt_links VALUES (?,?,?,?)",(GUILD_ID,10,102,"Alt"))
        self.c.execute("DELETE FROM alt_links WHERE wom_id=102")
        self.assertEqual(record_grace_verification(self.c,receipt,[("Main",101)],{},[page],now=now),"held")
    def test_activity_window_holds_invalid_paging_and_order(self):
        receipt,page,now=self.grace_fixture()
        left=self.start+dt.timedelta(hours=1)
        self.assertIsNone(complete_activity_window([page[::-1]],left,now=now))
        self.assertIsNone(complete_activity_window([page[:1],page[1:]],left,now=now))
        self.assertIsNone(complete_activity_window([page+page],left,now=now))
