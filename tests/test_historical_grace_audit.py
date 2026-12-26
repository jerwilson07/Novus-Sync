import datetime as dt
import sqlite3
import unittest

from tenure_history import (NOVUS_GUILD_ID as G, UTC, initialize_tenure_tables,
    iso, record_roster, store_group_activity)
from tenure_reconciliation import historical_grace_audit, historical_grace_holds
GROUP=25802
NOW=dt.datetime(2026,12,26,12,tzinfo=UTC)
OLD=dt.datetime(2026,8,1,tzinfo=UTC)
H=dt.timedelta(hours=1)
D=dt.timedelta(days=1)
LEFT=dt.datetime(2026,12,20,10,tzinfo=UTC)

def member(pid,when):
    return {"player":{"id":pid},"clientSyncJoinedAt":iso(when)}

class HistoricalGraceAuditTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.c=self.db.cursor()
        initialize_tenure_tables(self.c)
        self.c.execute("CREATE TABLE links (guild_id,discord_id,rsn,wom_id)")
        self.c.execute("CREATE TABLE alt_links (guild_id,discord_id,rsn,wom_id)")
        self.c.execute("INSERT INTO links VALUES (?,?,?,?)",(G,10,"Vecs",730257))
        self.c.execute("INSERT INTO alt_links VALUES (?,?,?,?)",(G,10,"alt",3089518))
        self.roster=[member(730257,OLD),member(3089518,OLD)]

    def event(self,pid,kind,when):
        store_group_activity(self.c,G,GROUP,[{"groupId":GROUP,"playerId":pid,
            "type":kind,"createdAt":iso(when)}])

    def episode(self,pid,joined,*,left=LEFT,reset=False):
        self.roster.append(member(pid,joined))
        self.c.execute("INSERT INTO tenure_rejoin_episodes VALUES (?,?,?,?,?)",
                       (G,GROUP,pid,iso(left),iso(joined)))
        self.event(pid,"joined",OLD)
        self.event(pid,"left",left)
        self.event(pid,"joined",joined)
        if reset:
            self.c.execute("INSERT INTO tenure_gap_resets VALUES (?,?,?,?,?)",
                           (G,GROUP,pid,iso(joined),iso(left)))

    def audit(self):
        before=list(self.db.iterdump())
        result={r["player_id"]:r for r in historical_grace_audit(self.c,G,GROUP,self.roster,now=NOW)}
        self.assertEqual(list(self.db.iterdump()),before)
        return result

    def test_whole_roster_short_long_ambiguous_and_founder(self):
        self.episode(1,LEFT+48*H,reset=True)
        self.episode(2,LEFT+48*H+dt.timedelta(seconds=1),reset=False)
        self.episode(3,LEFT+3*D,reset=True)
        self.episode(4,dt.datetime(2026,12,22,tzinfo=UTC),reset=True)
        self.roster.append(member(5,OLD))
        rows=self.audit()
        self.assertEqual(len(rows),7)
        self.assertEqual(rows[730257]["historical_status"],"founder_exempt")
        self.assertEqual(rows[3089518]["historical_status"],"founder_alt_exempt")
        self.assertEqual(rows[1]["historical_status"],"historical_restore_candidate")
        self.assertEqual(rows[2]["historical_status"],"historical_reset_candidate")
        self.assertEqual(rows[3]["historical_status"],"verified_historical_reset")
        self.assertEqual(rows[4]["historical_status"],"review_historical_48h_boundary")
        self.assertEqual(rows[5]["historical_status"],"already_correct")
        self.assertEqual(set(historical_grace_holds(rows.values())), {1,2,4})

    def test_conflicting_receipts_and_unverified_rename_not_actionable(self):
        self.episode(1,LEFT+H,reset=True)
        self.c.execute("INSERT INTO tenure_rejoin_episodes VALUES (?,?,?,?,?)",
                       (G,GROUP,1,iso(LEFT-H),iso(LEFT+H)))
        self.roster.append(member(2,OLD))
        self.event(2,"left",LEFT)
        self.event(2,"joined",LEFT+H)
        result=self.audit()
        self.assertEqual(result[1]["historical_status"],"review_conflicting_departure")
        self.assertEqual(result[2]["historical_status"],"already_correct")

    def test_old_observed_stint_and_activity_recovers_pre_episode_candidate(self):
        left=dt.datetime(2026,12,5,10,tzinfo=UTC)
        joined=left+3*D
        self.roster.append(member(1,joined))
        record_roster(self.c,G,GROUP,[member(1,OLD)],now=left-H)
        record_roster(self.c,G,GROUP,[member(1,joined)],now=joined+H)
        self.event(1,"joined",OLD)
        self.event(1,"left",left)
        self.event(1,"joined",joined)
        self.assertEqual(self.audit()[1]["historical_status"],"historical_reset_candidate")

if __name__=="__main__":
    unittest.main()
