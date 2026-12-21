"""Only roster-verified linked alts can appear after account verification."""
import datetime
import sqlite3
import unittest
from unittest.mock import patch

from cogs.verify_cog import verified_display_nickname


def wom(pid, name):
    return {"player": {"id": pid, "username": name.lower(), "displayName": name}}


class VerifiedDisplayTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.c = self.conn.cursor()
        self.c.executescript("""
            CREATE TABLE links(guild_id INTEGER, discord_id INTEGER, rsn TEXT, wom_id INTEGER);
            CREATE TABLE alt_links(guild_id INTEGER, discord_id INTEGER, rsn TEXT, wom_id INTEGER);
            INSERT INTO links VALUES (1,2,'Main',10);
            INSERT INTO alt_links VALUES (1,2,'ClanAlt',11);
            INSERT INTO alt_links VALUES (1,2,'FormerAlt',12);
        """)
        self.roster = {"memberships": [wom(10, "Main"), wom(11, "ClanAlt"), wom(13, "OtherAlt")]}

    def display(self, submission, current=None, clan=True, roster=True):
        return verified_display_nickname(
            self.c, 1, 2, submission, current, clan, self.roster if roster else None
        )

    def test_non_clan_and_unlinked_roster_alts_are_not_displayed(self):
        self.assertEqual(self.display("Main | Outside | OtherAlt"), "Main | ClanAlt")

    def test_verified_alt_stays_visible(self):
        self.assertEqual(self.display("Main / ClanAlt"), "Main / ClanAlt")

    def test_out_of_clan_linked_alt_is_not_newly_added(self):
        self.assertEqual(self.display("Main | FormerAlt", "Main"), "Main | ClanAlt")

    def test_guest_cannot_display_alts(self):
        self.assertEqual(self.display("Main | ClanAlt", clan=False), "Main")

    def test_unavailable_roster_does_not_allow_new_alts(self):
        self.assertEqual(self.display("Main | Outside", "Main | ClanAlt", roster=False), "Main | ClanAlt")

    def test_previously_visible_missing_alt_keeps_guard_and_link(self):
        old = "Main | FormerAlt"
        self.assertEqual(self.display("Main | Outside", old), "Main | ClanAlt | FormerAlt")
        self.c.execute("UPDATE nickname_change_candidates SET first_seen_at=?", (
            (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=25)).isoformat(),))
        self.assertEqual(self.display("Main | Outside", old), "Main | ClanAlt")
        self.assertEqual(self.c.execute("SELECT wom_id FROM alt_links ORDER BY wom_id").fetchall(), [(11,), (12,)])

    def test_preexisting_unlinked_alt_is_removed_immediately(self):
        self.assertEqual(self.display("Main | Outside", "Main | Outside"), "Main | ClanAlt")


if __name__ == "__main__":
    unittest.main()
