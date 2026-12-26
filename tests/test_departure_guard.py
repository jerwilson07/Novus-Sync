import datetime as dt
import sqlite3
import unittest
from departure_guard import *
from tenure_history import initialize_tenure_tables,store_group_activity
from novus_roles import ROLE_IDS

NOW=dt.datetime(2026,11,29,tzinfo=dt.timezone.utc)
def member(pid,name):
    return {"player":{"id":pid,"username":name}}

class DepartureGuardTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.c=self.db.cursor()
        initialize_tenure_tables(self.c)
        initialize(self.c)
    def test_active_renamed_account_or_alt_protects_member(self):
        self.assertIsNone(missing_accounts([("old",1)],{1:member(1,"new")}))
        self.assertIsNone(missing_accounts([("old",1),("alt",2)],{2:member(2,"alt")}))
        self.assertIsNone(missing_accounts([("old",1)],{3:member(3,"old")}))
        self.assertIsNone(missing_accounts([("old",None)],{}))
        self.assertEqual(missing_accounts([("old",1)],{3:member(3,"else")}),{1})
    def test_pending_or_merged_name_change_blocks_departure(self):
        self.assertTrue(possible_rename([{"oldName":"old","newName":"new","status":"pending","playerId":2}],1,{"old"},{}))
        self.assertTrue(possible_rename([{"oldName":"old","newName":"new","status":"approved","playerId":2}],1,{"old"},{2:member(2,"new")}))
        self.assertFalse(possible_rename([],1,{"old"},{}))
        self.assertTrue(possible_rename(None,1,{"old"},{}))
    def test_stale_pending_rename_only_releases_if_destination_absent(self):
        pending={"oldName":"old","newName":"new","status":"pending","playerId":1,
                 "createdAt":(NOW-dt.timedelta(days=3)).isoformat()}
        self.assertFalse(possible_rename([pending],1,{"old"},{},now=NOW))
        self.assertTrue(possible_rename([pending],1,{"old"},{2:member(2,"new")},now=NOW))
        self.assertTrue(possible_rename([dict(pending,createdAt=(NOW-dt.timedelta(hours=3)).isoformat())],1,{"old"},{},now=NOW))
        self.assertTrue(possible_rename([dict(pending,createdAt=None)],1,{"old"},{},now=NOW))
        self.assertTrue(possible_rename(None,1,{"old"},{},now=NOW))
    def test_requires_sustained_observations(self):
        for i in range(22):
            self.assertFalse(observe(self.c,1,2,"sig",NOW+dt.timedelta(minutes=15*i)))
        self.assertTrue(observe(self.c,1,2,"sig",NOW+dt.timedelta(hours=5,minutes=30)))
        clear(self.c,1,2)
        self.assertFalse(observe(self.c,1,2,"sig",NOW+dt.timedelta(hours=6)))
        self.assertFalse(observe(self.c,1,2,"sig",NOW+dt.timedelta(hours=8)))
    def test_uncertainty_window_and_confirmed_departure_share_clock(self):
        accounts=[("old",1)]
        for i in range(23):
            when=NOW+dt.timedelta(minutes=15*i)
            ready,alert=observe_absence(self.c,1,2,accounts,when)
            if i==16:
                self.assertTrue(alert)
                mark_uncertainty_alerted(self.c,1,2)
            if i>16:
                self.assertFalse(alert)
            if i<22:
                self.assertFalse(ready)
        self.assertTrue(ready)
        self.assertFalse(observe(self.c,1,2,"leave",when,absence_ready=True))
        self.assertTrue(observe(self.c,1,2,"leave",when+dt.timedelta(minutes=15),absence_ready=True))
        clear(self.c,1,2)
        self.assertEqual(observe_absence(self.c,1,2,accounts,when),(False,False))
    def test_uncertainty_cannot_authorize_removal_alone(self):
        accounts=[("old",1)]
        for i in range(23):
            when=NOW+dt.timedelta(minutes=15*i)
            ready,_=observe_absence(self.c,1,2,accounts,when)
        self.assertTrue(ready)
        self.assertFalse(observe(self.c,1,2,"leave",when,absence_ready=True))
        clear_confirmation(self.c,1,2)
        self.assertFalse(observe(self.c,1,2,"leave",when+dt.timedelta(minutes=15),absence_ready=True))
    def test_event_rejoin_invalidates_departure(self):
        store_group_activity(self.c,1,2,[{"groupId":2,"playerId":3,"type":"left","createdAt":NOW.isoformat()}])
        self.assertEqual(departure_events(self.c,1,2,{3},NOW),{3:NOW})
        store_group_activity(self.c,1,2,[{"groupId":2,"playerId":3,"type":"joined","createdAt":(NOW+dt.timedelta(minutes=1)).isoformat()}])
        self.assertIsNone(departure_events(self.c,1,2,{3},NOW+dt.timedelta(minutes=2)))
    def test_partial_roster_rejected(self):
        self.assertIsNone(roster_index({"id":2,"memberCount":3,"memberships":[member(1,"a")]},2))
        self.assertIsNotNone(roster_index({"id":2,"memberCount":1,"memberships":[member(1,"a")]},2))
    def test_former_member_without_tenure_role_is_scanned(self):
        self.assertTrue(has_departure_roles({ROLE_IDS["member"], ROLE_IDS["verified"]}))
        self.assertTrue(has_departure_roles({ROLE_IDS["trial member"]}))
        self.assertTrue(has_departure_roles({ROLE_IDS["grandmaster"]}))
        self.assertFalse(has_departure_roles({ROLE_IDS["verified"], ROLE_IDS["clan friend"]}))

    def test_all_nine_cp_tenure_roles_are_departure_candidates(self):
        from novus_roles import CP_TENURE_IDS, TENURE_IDS
        self.assertEqual(len(TENURE_IDS),6)  # legacy promotion ladder unchanged
        self.assertEqual(len(CP_TENURE_IDS),9)
        for name in ('templar','sovereign','ascendant'):
            self.assertNotIn(ROLE_IDS[name],TENURE_IDS)
            self.assertIn(ROLE_IDS[name],CLAN_ROLE_IDS)
            self.assertTrue(has_departure_roles({ROLE_IDS[name]}))

    def test_only_clan_roles_removed(self):
        for name in ("verified","clan friend","founder","council","moderator","trial moderator","event coordinator"):
            self.assertNotIn(ROLE_IDS[name],CLAN_ROLE_IDS)
        for name in ("member","trial member","squire","paragon","grandmaster","raid elder","infernal"):
            self.assertIn(ROLE_IDS[name],CLAN_ROLE_IDS)

    def test_unlinked_nearby_join_with_same_old_join_date_blocks_departure(self):
        from tenure_history import record_roster
        original=NOW-dt.timedelta(days=30)
        prior=member(1,"old")
        prior["clientSyncJoinedAt"]=original.isoformat()
        record_roster(self.c,1,2,[prior],now=NOW-dt.timedelta(days=1))
        store_group_activity(self.c,1,2,[{"groupId":2,"playerId":4,"type":"joined","createdAt":(NOW+dt.timedelta(minutes=1)).isoformat()}])
        renamed=member(4,"new")
        renamed["clientSyncJoinedAt"]=original.isoformat()
        self.assertTrue(paired_rename_possible(self.c,1,2,{1:NOW},{4:renamed},set()))
        self.assertFalse(paired_rename_possible(self.c,1,2,{1:NOW},{4:renamed},{4}))
        renamed["clientSyncJoinedAt"]=NOW.isoformat()
        self.assertFalse(paired_rename_possible(self.c,1,2,{1:NOW},{4:renamed},set()))
        renamed["clientSyncJoinedAt"]=None
        self.assertTrue(paired_rename_possible(self.c,1,2,{1:NOW},{4:renamed},set()))
