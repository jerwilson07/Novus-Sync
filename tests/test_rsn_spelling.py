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
    def test_confirmed_spelling_survives_wom_case_changes(self):
        remember(self.c,1,2,["xAffluence"])
        for display in ("xAffluence","xaffluence","Xaffluence"):
            player={"id":3,"username":"xaffluence","displayName":display}
            self.assertEqual(resolve(self.c,1,2,player),"xAffluence")
    def test_wom_display_name_wins_without_confirmed_spelling(self):
        player={"id":3,"username":"xaffluence","displayName":"xAffluence"}
        self.assertEqual(resolve(self.c,1,2,player),"xAffluence")
    def test_sirgrotesque_stays_confirmed(self):
        remember(self.c,1,2,["SirGrotesque"])
        player={"id":4,"username":"sirgrotesque","displayName":"sirgrotesque"}
        self.assertEqual(resolve(self.c,1,2,player),"SirGrotesque")
        self.assertEqual(resolve(self.c,1,2,{"id":4,"username":"newname","displayName":"NewName"}),"NewName")
    def test_missing_display_name_uses_confirmed_spelling_then_username(self):
        remember(self.c,1,2,["xAffluence"])
        for display in (None,"","  "):
            player={"id":3,"username":"xaffluence","displayName":display}
            self.assertEqual(resolve(self.c,1,2,player),"xAffluence")
            self.assertEqual(resolve(self.c,1,9,player),"xaffluence")
    def test_wrong_display_name_cannot_override_verified_identity(self):
        remember(self.c,1,2,["xAffluence"])
        self.assertEqual(resolve(self.c,1,2,{"id":3,"username":"xaffluence","displayName":"WrongName"}),"xAffluence")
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
    def test_legacy_feed_spelling_is_ignored(self):
        self.c.execute("CREATE TABLE rsn_feed_spelling(guild_id,player_id,name_key,spelling,seen_at)")
        self.c.execute("INSERT INTO rsn_feed_spelling VALUES(1,3,'xaffluence','XAFFLUENCE','2026-11-29')")
        self.assertEqual(resolve(self.c,1,2,{"id":3,"username":"xaffluence","displayName":"xAffluence"}),"xAffluence")
