import datetime as dt
import sqlite3
import unittest

from tenure_history import (
    NOVUS_GUILD_ID, TENURE_GRACE_PERIOD, REJOIN_GRACE_PERIOD, REJOIN_POLICY_EFFECTIVE, apply_tenure_resets,
    cumulative_effective_join, get_tenure_reset, initialize_tenure_tables,
    record_roster, set_manual_previous_tenure, store_group_activity,
)
G = NOVUS_GUILD_ID
GROUP = 25802
START = dt.datetime(2026, 11, 17, tzinfo=dt.timezone.utc)
OLD = START - dt.timedelta(days=60)
ZERO = dt.timedelta()

def member(pid, joined, name="Member"):
    return {"player": {"id": pid, "username": name.lower(), "displayName": name},
            "clientSyncJoinedAt": joined.isoformat() if joined else None}

class TenureResetTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.c = self.db.cursor()
        initialize_tenure_tables(self.c)
        self.addCleanup(self.db.close)

    def events(self, pid, *events, group=GROUP):
        store_group_activity(self.c, G, GROUP, [
            {"groupId": group, "playerId": pid, "type": kind, "createdAt": date.isoformat()}
            for kind, date in events
        ])

    def apply(self, *roster):
        return apply_tenure_resets(self.c, G, GROUP, list(roster), now=START + dt.timedelta(days=100))

    def reset(self, pid):
        return get_tenure_reset(self.c, G, GROUP, pid)

    def test_grace_period_boundaries_after_policy_effective_date(self):
        self.assertEqual(TENURE_GRACE_PERIOD, dt.timedelta(days=10))
        for pid, gap in enumerate((ZERO, dt.timedelta(days=8), dt.timedelta(days=10),
                                   dt.timedelta(days=10, seconds=1), dt.timedelta(days=11)), 1):
            joined = START + gap
            self.events(pid, ("joined", OLD), ("left", START), ("joined", joined))
            self.apply(member(pid, joined))
            expected = joined if gap > TENURE_GRACE_PERIOD else None
            self.assertEqual(self.reset(pid), expected)
            effective, credit = cumulative_effective_join(self.c, G, GROUP, pid, joined)
            self.assertEqual(credit, ZERO if expected else START-OLD)
            self.assertEqual(effective, joined-credit)

    def test_legacy_reset_rows_no_longer_override_policy(self):
        joined = START + dt.timedelta(days=8)
        self.events(1, ("joined", OLD), ("left", START), ("joined", joined))
        self.c.execute("INSERT INTO tenure_resets VALUES (?,?,?,?)", (G,GROUP,1,joined.isoformat()))
        self.c.execute("INSERT INTO tenure_staff_exceptions VALUES (?,?,?,?,?)",
                       (G,GROUP,"legacy",1,joined.isoformat()))
        self.apply(member(1, joined))
        self.assertIsNone(self.reset(1))
        self.assertEqual(cumulative_effective_join(self.c,G,GROUP,1,joined)[1],START-OLD)

    def test_multiple_rejoins_after_reset_keep_only_later_service(self):
        first = START + dt.timedelta(days=12)
        left = first + dt.timedelta(days=5)
        second = left + dt.timedelta(days=2)
        self.events(1, ("joined", OLD), ("left", START), ("joined", first),
                    ("left", left), ("joined", second))
        record_roster(self.c,G,GROUP,[member(1,first)],now=first+dt.timedelta(days=10))
        set_manual_previous_tenure(self.c,G,GROUP,1,100)
        self.apply(member(1,second))
        self.assertEqual(self.reset(1),first)
        self.assertEqual(cumulative_effective_join(self.c,G,GROUP,1,second),
                         (second-dt.timedelta(days=5),dt.timedelta(days=5)))
        self.assertEqual(cumulative_effective_join(self.c,G,GROUP,1,OLD)[0],first)
        third_left=second+dt.timedelta(days=2)
        third=third_left+dt.timedelta(days=11)
        self.events(1,("left",third_left),("joined",third))
        self.apply(member(1,third))
        self.assertEqual(self.reset(1),third)
        self.assertEqual(cumulative_effective_join(self.c,G,GROUP,1,third)[1],ZERO)

    def test_wom_only_readd_and_name_change_do_not_reset(self):
        self.events(1,("left",START),("joined",START+dt.timedelta(days=20)))
        self.apply(member(1,OLD,"Renamed"))
        self.assertIsNone(self.reset(1))

    def test_intervening_membership_blocks_unproven_long_absence(self):
        self.events(1,("left",START),("joined",START+dt.timedelta(days=2)))
        self.apply(member(1,START+dt.timedelta(days=20)))
        self.assertIsNone(self.reset(1))

    def test_manual_credit_or_roster_omission_is_not_departure_proof(self):
        record_roster(self.c,G,GROUP,[member(1,OLD)],now=START)
        record_roster(self.c,G,GROUP,[member(2,OLD)],now=START+dt.timedelta(days=1))
        set_manual_previous_tenure(self.c,G,GROUP,1,42)
        self.apply(member(1,START+dt.timedelta(days=20)))
        self.assertIsNone(self.reset(1))

    def test_other_group_or_missing_join_does_not_reset(self):
        self.events(1,("left",START),group=GROUP+1)
        self.events(2,("left",START))
        self.apply(member(1,START+dt.timedelta(days=20)),member(2,None))
        self.assertIsNone(self.reset(1))
        self.assertIsNone(self.reset(2))

    def test_first_verified_rejoin_immediately_resets_tenure_at_all_48_hour_boundaries(self):
        self.assertEqual(REJOIN_GRACE_PERIOD,dt.timedelta(hours=48))
        left=REJOIN_POLICY_EFFECTIVE+dt.timedelta(hours=1)
        for pid,gap in enumerate((dt.timedelta(seconds=1),dt.timedelta(hours=48),
                                  dt.timedelta(hours=48,seconds=1)),10):
            joined=left+gap
            self.events(pid,("joined",OLD),("left",left),("joined",joined))
            self.apply(member(pid,joined))
            self.assertEqual(self.reset(pid),joined)
            self.assertEqual(cumulative_effective_join(self.c,G,GROUP,pid,joined)[1],ZERO)
            self.assertEqual(self.apply(member(pid,joined))[0],[])
            self.assertEqual(self.c.execute("SELECT COUNT(*) FROM tenure_rejoin_episodes WHERE player_id=?",(pid,)).fetchone()[0],1)

    def test_previously_recorded_first_grace_episode_is_reconciled_idempotently(self):
        left=REJOIN_POLICY_EFFECTIVE+dt.timedelta(hours=1)
        joined=left+dt.timedelta(minutes=5)
        self.c.execute("INSERT INTO tenure_rejoin_episodes VALUES (?,?,?,?,?)",
                       (G,GROUP,1,left.isoformat(),joined.isoformat()))
        self.assertEqual(self.apply(member(1,joined))[0],[(1,joined)])
        self.assertEqual(self.reset(1),joined)
        self.assertEqual(self.apply(member(1,joined))[0],[])
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM tenure_rejoin_episodes").fetchone()[0],1)

    def test_second_verified_rejoin_resets_even_within_minutes_and_replays(self):
        first_left=REJOIN_POLICY_EFFECTIVE+dt.timedelta(hours=1)
        first=first_left+dt.timedelta(hours=2)
        self.events(1,("joined",OLD),("left",first_left),("joined",first))
        self.assertEqual(self.apply(member(1,first))[0],[(1,first)])
        self.assertEqual(self.reset(1),first)
        record_roster(self.c,G,GROUP,[member(1,first)],now=first+dt.timedelta(minutes=5))
        self.assertEqual(self.apply(member(1,first,"Renamed"))[0],[])
        self.assertEqual(self.reset(1),first)
        second_left=first+dt.timedelta(hours=6)
        second=second_left+dt.timedelta(minutes=5)
        self.events(1,("left",second_left),("joined",second))
        self.assertEqual(self.apply(member(1,second))[0],[(1,second)])
        self.assertEqual(self.reset(1),second)
        self.assertEqual(cumulative_effective_join(self.c,G,GROUP,1,second)[1],ZERO)
        self.assertEqual(self.apply(member(1,second))[0],[])
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM tenure_rejoin_episodes WHERE player_id=1").fetchone()[0],2)

    def test_name_change_wom_only_readd_and_duplicate_do_not_reset_or_create_episodes(self):
        left=REJOIN_POLICY_EFFECTIVE+dt.timedelta(hours=1)
        self.events(1,("joined",OLD),("left",left),("joined",left+dt.timedelta(minutes=5)))
        self.apply(member(1,OLD,"Renamed"))
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM tenure_rejoin_episodes").fetchone()[0],0)
        genuine_left=left+dt.timedelta(days=1)
        joined=genuine_left+dt.timedelta(hours=1)
        self.events(1,("left",genuine_left),("joined",joined))
        self.apply(member(1,joined))
        self.apply(member(1,joined))
        self.assertEqual(self.reset(1),joined)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM tenure_rejoin_episodes").fetchone()[0],1)

    def test_prior_policy_departure_does_not_create_new_policy_episode(self):
        previous_left=REJOIN_POLICY_EFFECTIVE-dt.timedelta(days=5)
        previous=previous_left+dt.timedelta(days=3)
        self.events(1,("joined",OLD),("left",previous_left),("joined",previous))
        self.apply(member(1,previous))
        record_roster(self.c,G,GROUP,[member(1,previous)],now=previous)
        left=REJOIN_POLICY_EFFECTIVE+dt.timedelta(hours=1)
        joined=left+dt.timedelta(hours=5)
        self.events(1,("left",left),("joined",joined))
        self.apply(member(1,joined))
        self.assertEqual(self.reset(1),joined)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM tenure_rejoin_episodes").fetchone()[0],1)

    def test_same_day_delayed_wom_events_do_not_reset(self):
        self.events(1,("left",START+dt.timedelta(hours=3)),("joined",START+dt.timedelta(hours=4)))
        self.apply(member(1,START+dt.timedelta(hours=2)))
        self.assertIsNone(self.reset(1))

    def test_norain_later_confirmed_rejoin_uses_stable_id_and_discards_prior_service(self):
        pid=2697773
        earlier=dt.datetime(2026,11,20,tzinfo=dt.timezone.utc)
        joined=dt.datetime(2026,12,17,tzinfo=dt.timezone.utc)
        self.apply(member(pid,earlier,"NoRain"))
        self.assertEqual(self.reset(pid),earlier)
        self.events(pid,("joined",OLD),("left",START),("joined",earlier))
        self.assertEqual(self.apply(member(pid,joined,"Renamed"))[0],[(pid,joined)])
        self.assertEqual(self.reset(pid),joined)
        effective,credit=cumulative_effective_join(self.c,G,GROUP,pid,joined)
        self.assertEqual(effective,joined)
        self.assertEqual(credit,ZERO)
        self.assertEqual(self.apply(member(pid,joined,"Renamed"))[0],[])
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM tenure_staff_exceptions WHERE player_id=?",(pid,)).fetchone()[0],2)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM tenure_rejoin_episodes WHERE player_id=?",(pid,)).fetchone()[0],0)

    def test_norain_receipt_is_fixed_to_verified_join_and_stable_id(self):
        pid=2697773
        joined=dt.datetime(2026,12,17,tzinfo=dt.timezone.utc)
        self.apply(member(pid,joined+dt.timedelta(days=1),"Renamed"))
        self.apply(member(77,joined,"Other"))
        self.assertIsNone(self.reset(pid))
        self.assertIsNone(self.reset(77))
        apply_tenure_resets(self.c,G,GROUP+1,[member(pid,joined,"Renamed")],now=joined+dt.timedelta(days=1))
        self.assertIsNone(get_tenure_reset(self.c,G,GROUP+1,pid))
        self.apply(member(pid,joined,"Renamed"))
        self.apply(member(pid,joined+dt.timedelta(days=3),"Renamed"))
        self.assertEqual(self.reset(pid),joined)

if __name__ == "__main__":
    unittest.main()
