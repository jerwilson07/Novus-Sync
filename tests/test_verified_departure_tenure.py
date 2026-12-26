import datetime as dt
import sqlite3
import unittest

from tenure_history import initialize_tenure_tables, NOVUS_GUILD_ID, UTC, record_roster
from tenure_reconciliation import (
    apply_live_confirmed_rejoins, confirmed_departure_rejoins,
    record_confirmed_tenure_departure,
)

G = NOVUS_GUILD_ID
GROUP = 25802
PID = 123456
OWNER = 101

def at(value):
    return dt.datetime.fromisoformat(value).replace(tzinfo=UTC)

def entry(pid, stamp):
    return {"player":{"id":pid}, "clientSyncJoinedAt":stamp}

class VerifiedDepartureTenureTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.c = self.db.cursor()
        initialize_tenure_tables(self.c)
        self.c.execute("CREATE TABLE links (guild_id,discord_id,rsn,wom_id)")
        self.c.execute("CREATE TABLE alt_links (guild_id,discord_id,rsn,wom_id)")
        self.c.execute("INSERT INTO links VALUES (?,?,?,?)",(G,100,"Vecs",730257))
        self.c.execute("INSERT INTO links VALUES (?,?,?,?)",(G,OWNER,"Returning",PID))
        self.old = "2026-09-01T00:00:00+00:00"
        self.new = "2026-12-24T00:00:00+00:00"
        self.left = at("2026-12-24T10:00:00")
        self.checked = at("2026-12-24T15:30:00")
        self.roster = [entry(730257,self.old),entry(PID,self.new)]
        record_roster(self.c,G,GROUP,[entry(PID,self.old)],now=at("2026-12-23T00:00:00"))
        self.c.execute("INSERT INTO tenure_manual_credit VALUES (?,?,?,?,?)",
                       (G,GROUP,PID,90,self.old))

    def receipt(self):
        return record_confirmed_tenure_departure(self.c,G,GROUP,OWNER,
                  [("Returning",PID)],{PID:self.left},now=self.checked)

    def test_same_day_verified_departure_resets_and_binds_return_once(self):
        self.assertEqual(self.receipt(),1)
        self.assertEqual(self.receipt(),0)
        changes=apply_live_confirmed_rejoins(self.c,G,GROUP,self.roster,backup_database=lambda c: None)
        self.assertEqual([r["player_id"] for r in changes],[PID])
        self.assertEqual(changes[0]["proposed_join"],self.new)
        self.assertEqual(confirmed_departure_rejoins(self.c,G,GROUP,self.roster),{})
        self.roster[1]["clientSyncJoinedAt"]="2026-12-25T00:00:00+00:00"
        self.assertEqual(confirmed_departure_rejoins(self.c,G,GROUP,self.roster),{})
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM tenure_rejoin_episodes").fetchone()[0],0)

    def test_same_old_join_and_changed_owner_hold(self):
        self.receipt()
        self.roster[1]["clientSyncJoinedAt"]=self.old
        self.assertEqual(confirmed_departure_rejoins(self.c,G,GROUP,self.roster),{})
        self.roster[1]["clientSyncJoinedAt"]=self.new
        self.c.execute("UPDATE links SET discord_id=102 WHERE wom_id=?",(PID,))
        self.assertEqual(confirmed_departure_rejoins(self.c,G,GROUP,self.roster),{})

    def test_founder_and_uncertain_ownership_no_receipt(self):
        self.assertEqual(record_confirmed_tenure_departure(self.c,G,GROUP,100,
            [("Vecs",730257)],{730257:self.left},now=self.checked),0)
        self.assertEqual(record_confirmed_tenure_departure(self.c,G,GROUP,OWNER,
            [("Returning",PID)],{},now=self.checked),0)
        self.c.execute("INSERT INTO alt_links VALUES (?,?,?,?)",(G,103,"Ambiguous",PID))
        self.assertEqual(self.receipt(),0)

    def test_no_same_day_proof_without_prior_stint(self):
        self.c.execute("DELETE FROM tenure_observed")
        self.assertEqual(self.receipt(),1)
        self.assertEqual(confirmed_departure_rejoins(self.c,G,GROUP,self.roster),{})
        self.roster[1]["clientSyncJoinedAt"]="2026-12-25T00:00:00+00:00"
        self.assertEqual(confirmed_departure_rejoins(self.c,G,GROUP,self.roster)[PID][0],
                         "2026-12-25T00:00:00+00:00")

if __name__ == "__main__":
    unittest.main()
