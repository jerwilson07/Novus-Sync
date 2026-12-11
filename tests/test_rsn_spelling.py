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

    def test_unresolved_chat_conflict_preserves_member_spelling(self):
        from rsn_spelling import save_chat_spelling
        player={"id":3,"username":"xaffluence","displayName":"xaffluence"}
        self.assertTrue(save_chat_spelling(self.c,1,player,"xAffluence","2026-11-29T06:00:00+00:00"))
        self.assertFalse(save_chat_spelling(self.c,1,player,"Xaffluence","2026-11-29T05:00:00+00:00"))
        self.assertEqual(resolve(self.c,1,2,player),"xAffluence")
        remember(self.c,1,2,["XAffluence"])
        self.assertEqual(resolve(self.c,1,2,player),"XAffluence")
        renamed={"id":3,"username":"newname","displayName":"newname"}
        self.assertTrue(save_chat_spelling(self.c,1,renamed,"NewName","2026-11-29T07:00:00+00:00"))
        self.assertEqual(resolve(self.c,1,2,renamed),"NewName")
        self.assertEqual(resolve(self.c,1,2,{"id":4,"username":"xaffluence"}),"xaffluence")
        self.assertEqual(resolve(self.c,1,2,player),"xaffluence")
    def test_chat_cannot_attach_unrelated_spelling(self):
        from rsn_spelling import save_chat_spelling
        self.assertFalse(save_chat_spelling(self.c,1,{"id":3,"username":"xaffluence"},"SirGrotesque","2026-11-29"))

    def test_read_only_audit_does_not_mutate_or_create_tables(self):
        player={"id":3,"username":"xaffluence","displayName":"xAffluence"}
        self.assertEqual(resolve(self.c,1,2,player,read_only=True),"xAffluence")
        self.assertIsNone(self.c.execute("SELECT 1 FROM sqlite_master WHERE name='rsn_spelling'").fetchone())
        remember(self.c,1,2,["xAffluence"])
        self.db.commit()
        changes=self.db.total_changes
        self.assertEqual(resolve(self.c,1,2,player,read_only=True),"xAffluence")
        self.assertEqual(self.db.total_changes,changes)
        self.assertFalse(self.db.in_transaction)

    def test_member_submission_wins_even_if_chat_and_wom_agree(self):
        from rsn_spelling import save_chat_spelling
        remember(self.c,1,2,["xAffluence"])
        player={"id":3,"username":"xaffluence","displayName":"XAffluence"}
        self.assertEqual(resolve(self.c,1,2,player),"xAffluence")
        save_chat_spelling(self.c,1,player,"XAffluence","2026-12-01T12:00:00+00:00")
        self.assertEqual(resolve(self.c,1,2,player),"xAffluence")
        self.assertEqual(resolve(self.c,1,2,player,read_only=True),"xAffluence")
        self.assertEqual(self.c.execute("SELECT spelling FROM rsn_spelling WHERE discord_id=2").fetchone()[0],"xAffluence")

    def test_normalized_lowercase_cannot_erase_intentional_capitals(self):
        from rsn_spelling import save_chat_spelling
        remember(self.c,1,2,["xAffluence"])
        player={"id":3,"username":"xaffluence","displayName":"xaffluence"}
        save_chat_spelling(self.c,1,player,"xaffluence","2026-12-01T12:00:00+00:00")
        self.assertEqual(resolve(self.c,1,2,player),"xAffluence")

    def test_three_way_conflict_preserves_member_input(self):
        from rsn_spelling import choose_display_spelling
        self.assertEqual(choose_display_spelling("xAffluence","Xaffluence","XAffluence","xaffluence"),"xAffluence")

    def test_council_confirmed_itssully_spelling_is_scoped_to_verified_novus_link(self):
        guild = 1532817291048124466
        self.c.execute("INSERT INTO links VALUES(?,?,?,?)",(guild,8,"itssully",42))
        player={"id":42,"username":"itssully","displayName":"itssully"}
        self.assertEqual(resolve(self.c,guild,8,player),"ItsSully")
        self.assertEqual(resolve(self.c,guild,8,player,read_only=True),"ItsSully")
        self.assertEqual(resolve(self.c,guild,9,player),"itssully")
        self.assertEqual(resolve(self.c,guild,8,dict(player,id=43)),"itssully")
        self.assertEqual(resolve(self.c,1,8,player),"itssully")
        self.assertEqual(resolve(self.c,guild,8,{"id":42,"username":"renamed","displayName":"Renamed"}),"Renamed")

    def test_strict_priority_preserves_lowercase_when_deliberately_submitted(self):
        from rsn_spelling import choose_display_spelling
        self.assertEqual(choose_display_spelling("vecs","Vecs","Vecs","vecs"),"vecs")
        self.assertEqual(choose_display_spelling(None,"Vecs","VECS","vecs"),"Vecs")
        self.assertEqual(choose_display_spelling(None,None,"Vecs","vecs"),"Vecs")
        self.assertEqual(choose_display_spelling(None,None,None,"vecs"),"vecs")
