import datetime
import sqlite3
import unittest

from tenure_history import initialize_tenure_tables, NOVUS_GUILD_ID, UTC
from tenure_reconciliation import audit_tenure, apply_verified_rejoins, live_audit_report, apply_live_confirmed_rejoins, backup_live_tenure_database


class RetrospectiveTenureAuditTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.cursor = self.db.cursor()
        initialize_tenure_tables(self.cursor)
        self.group = 25802
        self.join = "2026-12-18T00:00:00+00:00"
        self.roster = [{"player": {"id": i}, "clientSyncJoinedAt": self.join} for i in (1, 2, 3, 4, 5)]
        for i in (1, 2, 3, 4):
            self.cursor.execute("INSERT INTO tenure_manual_credit VALUES (?, ?, ?, ?, ?)",
                                (NOVUS_GUILD_ID, self.group, i, 90, self.join))

    def audit(self, **kw):
        return audit_tenure(self.cursor, NOVUS_GUILD_ID, self.group, self.roster,
                            founder_id=1, now=datetime.datetime(2026, 12, 25, tzinfo=UTC), **kw)

    def test_verified_rejoin_and_exemptions(self):
        before = list(self.db.iterdump())
        rows = {r["player_id"]: r for r in self.audit(confirmed_rejoins={1: self.join, 2: self.join},
                                                     confirmed_renames={3: self.join})}
        self.assertEqual(rows[1]["status"], "founder_exempt")
        self.assertEqual(rows[2]["status"], "verified_rejoin")
        self.assertEqual(rows[2]["proposed_join"], self.join)
        self.assertEqual(rows[3]["status"], "confirmed_rename_preserve")
        self.assertEqual(rows[4]["status"], "review_departure_or_rename")
        self.assertEqual(rows[5]["status"], "already_correct")
        self.assertEqual(list(self.db.iterdump()), before)

    def test_apply_only_verified_rejoin_and_idempotent(self):
        kwargs = dict(founder_id=1, confirmed_rejoins={1: self.join, 2: self.join},
                      confirmed_renames={3: self.join},
                      now=datetime.datetime(2026, 12, 25, tzinfo=UTC))
        applied = apply_verified_rejoins(self.cursor, NOVUS_GUILD_ID, self.group, self.roster, **kwargs)
        self.assertEqual([r["player_id"] for r in applied], [2])
        self.assertEqual(self.audit()[1]["status"], "already_correct")
        self.assertEqual(apply_verified_rejoins(self.cursor, NOVUS_GUILD_ID, self.group, self.roster, **kwargs), [])
        self.assertEqual(self.cursor.execute("SELECT COUNT(*) FROM tenure_rejoin_episodes").fetchone()[0], 0)
        self.assertEqual(self.cursor.execute("SELECT COUNT(*) FROM tenure_manual_credit").fetchone()[0], 4)

    def test_live_report_resolves_unique_founder_link(self):
        self.cursor.execute("CREATE TABLE links (guild_id, discord_id, rsn, wom_id)")
        self.cursor.execute("CREATE TABLE alt_links (guild_id, discord_id, rsn, wom_id)")
        self.cursor.execute("INSERT INTO links VALUES (?, ?, ?, ?)",
                            (NOVUS_GUILD_ID, 100, "Vecs", 1))
        before = list(self.db.iterdump())
        rows = live_audit_report(self.cursor, NOVUS_GUILD_ID, self.group, self.roster)
        self.assertEqual(rows[0]["status"], "founder_exempt")
        self.assertEqual(rows[1]["status"], "review_departure_or_rename")
        self.assertEqual(list(self.db.iterdump()), before)
        self.cursor.execute("INSERT INTO alt_links VALUES (?, ?, ?, ?)",
                            (NOVUS_GUILD_ID, 101, "Other", 1))
        with self.assertRaises(ValueError):
            live_audit_report(self.cursor, NOVUS_GUILD_ID, self.group, self.roster)

    def test_live_correction_requires_stable_primary_and_exact_join(self):
        self.cursor.execute("CREATE TABLE links (guild_id, discord_id, rsn, wom_id)")
        self.cursor.execute("CREATE TABLE alt_links (guild_id, discord_id, rsn, wom_id)")
        self.cursor.execute("INSERT INTO links VALUES (?, ?, ?, ?)",
                            (NOVUS_GUILD_ID, 100, "Vecs", 730257))
        self.cursor.execute("INSERT INTO links VALUES (?, ?, ?, ?)",
                            (NOVUS_GUILD_ID, 101, "Returning member", 280086))
        joined = "2026-12-21T00:00:00+00:00"
        for i in (730257, 280086):
            self.cursor.execute("INSERT INTO tenure_manual_credit VALUES (?, ?, ?, ?, ?)",
                                (NOVUS_GUILD_ID, self.group, i, 90, joined))
        roster = [{"player": {"id": 730257}, "clientSyncJoinedAt": joined},
                  {"player": {"id": 280086}, "clientSyncJoinedAt": "2026-12-22T00:00:00+00:00"}]
        self.assertEqual(apply_live_confirmed_rejoins(self.cursor, NOVUS_GUILD_ID, self.group, roster, backup_database=lambda c: None), [])
        roster[1]["clientSyncJoinedAt"] = joined
        self.cursor.execute("INSERT INTO alt_links VALUES (?, ?, ?, ?)",
                            (NOVUS_GUILD_ID, 102, "Ambiguous", 280086))
        self.assertEqual(apply_live_confirmed_rejoins(self.cursor, NOVUS_GUILD_ID, self.group, roster, backup_database=lambda c: None), [])
        self.cursor.execute("DELETE FROM alt_links")
        def fail_backup(cursor):
            raise RuntimeError("backup unavailable")
        with self.assertRaises(RuntimeError):
            apply_live_confirmed_rejoins(self.cursor, NOVUS_GUILD_ID, self.group, roster,
                                        backup_database=fail_backup)
        changed = apply_live_confirmed_rejoins(self.cursor, NOVUS_GUILD_ID, self.group, roster, backup_database=lambda c: None)
        self.assertEqual([r["player_id"] for r in changed], [280086])
        self.assertEqual(apply_live_confirmed_rejoins(self.cursor, NOVUS_GUILD_ID, self.group, roster, backup_database=lambda c: None), [])
        self.assertEqual(self.cursor.execute("SELECT COUNT(*) FROM tenure_rejoin_episodes").fetchone()[0], 0)

    def test_iron_bridge_and_verified_founder_alt(self):
        self.cursor.execute("CREATE TABLE links (guild_id, discord_id, rsn, wom_id)")
        self.cursor.execute("CREATE TABLE alt_links (guild_id, discord_id, rsn, wom_id)")
        self.cursor.execute("INSERT INTO links VALUES (?, ?, ?, ?)",
                            (NOVUS_GUILD_ID, 100, "Vecs", 730257))
        self.cursor.execute("INSERT INTO links VALUES (?, ?, ?, ?)",
                            (NOVUS_GUILD_ID, 101, "Iron Bridge", 1813287))
        self.cursor.execute("INSERT INTO alt_links VALUES (?, ?, ?, ?)",
                            (NOVUS_GUILD_ID, 100, "Founder alt", 3089518))
        date = "2026-12-14T00:00:00+00:00"
        roster = [{"player": {"id": i}, "clientSyncJoinedAt": date}
                  for i in (730257, 1813287, 3089518)]
        for i in (730257, 1813287, 3089518):
            self.cursor.execute("INSERT INTO tenure_manual_credit VALUES (?, ?, ?, ?, ?)",
                                (NOVUS_GUILD_ID, self.group, i, 90, date))
        report = {r["player_id"]: r for r in live_audit_report(self.cursor, NOVUS_GUILD_ID, self.group, roster)}
        self.assertEqual(report[3089518]["status"], "founder_alt_exempt")
        changed = apply_live_confirmed_rejoins(self.cursor, NOVUS_GUILD_ID, self.group, roster,
                                              backup_database=lambda c: None)
        self.assertEqual([r["player_id"] for r in changed], [1813287])
        self.assertEqual(apply_live_confirmed_rejoins(self.cursor, NOVUS_GUILD_ID, self.group, roster,
                                                     backup_database=lambda c: None), [])
        self.cursor.execute("UPDATE alt_links SET discord_id=102 WHERE wom_id=3089518")
        report = {r["player_id"]: r for r in live_audit_report(self.cursor, NOVUS_GUILD_ID, self.group, roster)}
        self.assertEqual(report[3089518]["status"], "review_departure_or_rename")

    def test_persistent_backup_contains_original_database(self):
        import tempfile
        from pathlib import Path
        from contextlib import closing
        with tempfile.TemporaryDirectory() as tmp:
            with closing(sqlite3.connect(str(Path(tmp) / "test.db"))) as conn:
                conn.execute("CREATE TABLE example (value TEXT)")
                conn.execute("INSERT INTO example VALUES ('before')")
                conn.commit()
                path = backup_live_tenure_database(conn.cursor())
                conn.execute("UPDATE example SET value='after'")
                conn.commit()
                with closing(sqlite3.connect(path)) as backup:
                    self.assertEqual(backup.execute("SELECT value FROM example").fetchone(), ("before",))

    def test_stale_confirmation_does_not_apply(self):
        rows = self.audit(confirmed_rejoins={2: "2026-12-17T00:00:00+00:00"})
        self.assertEqual(rows[1]["status"], "review_departure_or_rename")

    def test_missing_founder_fails_closed(self):
        self.roster = self.roster[1:]
        with self.assertRaises(ValueError):
            self.audit()

    def test_duplicate_identity_fails_closed(self):
        self.roster.append(self.roster[0])
        with self.assertRaises(ValueError):
            self.audit()

if __name__ == "__main__":
    unittest.main()
