import sqlite3
import unittest
from rsn_spelling import remember, resolve

class RSNSpellingTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.c = self.db.cursor()
        self.c.executescript("""
        CREATE TABLE links(guild_id,discord_id,rsn,wom_id);
        CREATE TABLE alt_links(guild_id,discord_id,rsn,wom_id);
        INSERT INTO links VALUES(1,2,'xaffluence',3);
        """)
    def test_member_confirmation_and_verified_roster_priority(self):
        player = {"id":3,"username":"xaffluence","displayName":"xaffluence"}
        remember(self.c,1,2,["xAffluence"])
        self.assertEqual(resolve(self.c,1,2,player),"xAffluence")
        self.assertEqual(resolve(self.c,1,2,player,verified_ingame_name="XAffluence"),"XAffluence")
        self.assertEqual(resolve(self.c,1,2,player,verified_ingame_name="Unrelated"),"xAffluence")
        self.assertEqual(resolve(self.c,1,9,player),"xaffluence")
    def test_rename_invalidates_previous_confirmation(self):
        remember(self.c,1,2,["xAffluence"])
        self.assertEqual(resolve(self.c,1,2,{"id":3,"username":"newname","displayName":"NewName"}),"NewName")
        self.assertEqual(resolve(self.c,1,2,{"id":3,"username":"xaffluence"}),"xaffluence")
    def test_unlinked_confirmation_binds_when_account_verified(self):
        remember(self.c,1,9,["MyAlt"])
        self.assertEqual(resolve(self.c,1,9,{"id":4,"username":"myalt"}),"MyAlt")
        self.assertEqual(resolve(self.c,1,9,{"id":5,"username":"myalt"}),"myalt")
    def test_unconfirmed_saved_case_is_not_preferred_to_wom_username(self):
        self.assertEqual(resolve(self.c,1,2,{"id":3,"username":"xaffluence"},"XAffluence"),"xaffluence")

    def test_feed_spelling_wins_and_older_feed_cannot_overwrite(self):
        from rsn_spelling import save_feed_spelling
        player={"id":3,"username":"xaffluence","displayName":"xaffluence"}
        remember(self.c,1,2,["xAffluence"])
        self.assertTrue(save_feed_spelling(self.c,1,player,"XAffluence","2026-11-29T05:00:00+00:00"))
        self.assertFalse(save_feed_spelling(self.c,1,player,"xaffluence","2026-11-28T05:00:00+00:00"))
        self.assertEqual(resolve(self.c,1,2,player),"XAffluence")
        self.assertEqual(resolve(self.c,1,2,{"id":3,"username":"newname"}),"newname")
        self.assertEqual(resolve(self.c,1,2,{"id":4,"username":"xaffluence"}),"xaffluence")

    def test_staff_correction_is_id_bound_and_one_time(self):
        from rsn_spelling import recover_staff_confirmed
        self.c.execute("CREATE TABLE bot_stats(key TEXT PRIMARY KEY,value TEXT)")
        player={"id":3,"username":"xaffluence","displayName":"xaffluence"}
        remember(self.c,1,2,["Xaffluence"])
        self.assertTrue(recover_staff_confirmed(self.c,1,2,player))
        self.assertEqual(resolve(self.c,1,2,player),"xAffluence")
        remember(self.c,1,2,["XAffluence"])
        self.assertFalse(recover_staff_confirmed(self.c,1,2,player))
        self.assertEqual(resolve(self.c,1,2,player),"XAffluence")
        self.assertEqual(resolve(self.c,1,2,{"id":3,"username":"newname"}),"newname")
