import datetime as dt
import sqlite3
import unittest

from tenure_history import (
    NOVUS_GUILD_ID as G, UTC, TENURE_RESTORE_EFFECTIVE as EFFECTIVE,
    apply_tenure_resets, current_grace_decision, cumulative_effective_join,
    get_tenure_reset, initialize_tenure_tables, record_roster, store_group_activity,
    tenure_grace_decision,
)
from tenure_reconciliation import (
    apply_live_confirmed_rejoins, live_audit_report, record_confirmed_tenure_departure,
)

GROUP = 25802
PID = 123456
H = dt.timedelta(hours=1)
D = dt.timedelta(days=1)
OLD = EFFECTIVE - 90 * D
LEFT = EFFECTIVE + 5 * H

def member(pid, joined):
    return {"player": {"id": pid}, "clientSyncJoinedAt": joined.isoformat()}

class TenureGraceTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.c = self.db.cursor()
        initialize_tenure_tables(self.c)

    def events(self, pid, *events):
        store_group_activity(self.c, G, GROUP, [
            {"groupId": GROUP, "playerId": pid, "type": kind, "createdAt": moment.isoformat()}
            for kind, moment in events
        ])

    def test_exact_48_hours_inclusive_and_past_cutoff(self):
        for pid, gap in enumerate((H, 48*H, 48*H+dt.timedelta(seconds=1)), 1):
            joined = LEFT + gap
            self.events(pid, ("joined", OLD), ("left", LEFT), ("joined", joined))
            roster = [member(pid, joined)]
            apply_tenure_resets(self.c, G, GROUP, roster, now=joined+H)
            expected = joined if gap > 48*H else None
            self.assertEqual(get_tenure_reset(self.c, G, GROUP, pid), expected)
            credit = dt.timedelta(0) if expected else LEFT-OLD
            self.assertEqual(cumulative_effective_join(self.c, G, GROUP, pid, joined),
                             (joined-credit, credit))
            self.assertEqual(apply_tenure_resets(self.c, G, GROUP, roster, now=joined+D)[0], [])

    def test_repeated_short_returns_and_long_return_then_short(self):
        first = LEFT + 5*H
        left2 = first + 3*D
        second = left2 + 2*H
        left3 = second + 4*D
        third = left3 + 3*D
        left4 = third + 5*D
        fourth = left4 + H
        self.events(PID, ("joined", OLD), ("left", LEFT), ("joined", first),
                    ("left", left2), ("joined", second), ("left", left3),
                    ("joined", third), ("left", left4), ("joined", fourth))
        for joined in (first, second, third, fourth):
            apply_tenure_resets(self.c, G, GROUP, [member(PID, joined)], now=joined+H)
            record_roster(self.c, G, GROUP, [member(PID, joined)], now=joined+H)
        self.assertEqual(get_tenure_reset(self.c, G, GROUP, PID), third)
        self.assertEqual(cumulative_effective_join(self.c, G, GROUP, PID, fourth)[1], 5*D)

    def test_date_precision_not_false_reset_or_restore(self):
        midnight = dt.datetime(2026, 12, 28, tzinfo=UTC)
        self.assertEqual(tenure_grace_decision(LEFT, midnight, midnight+2*H), "restore")
        self.assertEqual(tenure_grace_decision(LEFT, midnight, midnight+2*D), "review")
        self.assertEqual(tenure_grace_decision(LEFT, midnight+D, midnight+2*D), "reset")
        self.events(PID, ("joined", OLD), ("left", LEFT), ("joined", midnight+H))
        apply_tenure_resets(self.c, G, GROUP, [member(PID, midnight)], now=midnight+2*D)
        self.assertEqual(current_grace_decision(self.c,G,GROUP,PID,midnight), "review")
        self.assertIsNone(get_tenure_reset(self.c,G,GROUP,PID))
        self.assertEqual(cumulative_effective_join(self.c,G,GROUP,PID,midnight)[1], dt.timedelta(0))

    def test_guard_same_day_return_preserves_proven_prior_stint(self):
        self.c.execute("CREATE TABLE links (guild_id,discord_id,rsn,wom_id)")
        self.c.execute("CREATE TABLE alt_links (guild_id,discord_id,rsn,wom_id)")
        self.c.execute("INSERT INTO links VALUES (?,?,?,?)",(G,100,"Vecs",730257))
        self.c.execute("INSERT INTO links VALUES (?,?,?,?)",(G,101,"Member",PID))
        day = LEFT.replace(hour=0)
        observed = LEFT + 10*H
        record_roster(self.c,G,GROUP,[member(PID,OLD)],now=LEFT-H)
        self.assertEqual(record_confirmed_tenure_departure(self.c,G,GROUP,101,
                         [("Member",PID)],{PID:LEFT},now=LEFT+6*H),1)
        roster = [member(730257,OLD),member(PID,day)]
        apply_live_confirmed_rejoins(self.c,G,GROUP,roster,now=observed,backup_database=lambda c: None)
        self.assertEqual(current_grace_decision(self.c,G,GROUP,PID,day),"restore")
        self.assertIsNone(get_tenure_reset(self.c,G,GROUP,PID))
        self.assertEqual(cumulative_effective_join(self.c,G,GROUP,PID,day), (observed-(LEFT-OLD), LEFT-OLD))
        self.assertEqual(live_audit_report(self.c,G,GROUP,roster,now=observed)[1]["status"],"founder_exempt")
        self.assertEqual(live_audit_report(self.c,G,GROUP,roster,now=observed)[0]["status"],"verified_grace_restore")
        apply_live_confirmed_rejoins(self.c,G,GROUP,roster,now=observed+D,backup_database=lambda c: None)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM tenure_grace_decisions").fetchone()[0],1)

    def test_rename_same_join_and_founder_not_reset(self):
        for pid in (PID,730257,3089518):
            self.events(pid,("joined", OLD),("left",LEFT),("joined",LEFT+3*D))
        apply_tenure_resets(self.c,G,GROUP,[member(PID,OLD),member(730257,LEFT+3*D),
                                          member(3089518,LEFT+3*D)],now=LEFT+4*D)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM tenure_grace_decisions").fetchone()[0],0)
        for pid in (PID,730257,3089518):
            self.assertIsNone(get_tenure_reset(self.c,G,GROUP,pid))

if __name__ == "__main__":
    unittest.main()
