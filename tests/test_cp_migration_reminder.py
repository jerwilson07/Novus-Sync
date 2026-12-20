import tempfile
import unittest
from pathlib import Path
from cp_migration_reminder import Attempts,targets,MESSAGE

class ReminderTests(unittest.TestCase):
    def test_only_verified_current_affected_full_members(self):
        def row(did,wid,status,membership="member"):
            return dict(discord_id=did,wom_id=wid,status=status,membership=membership)
        report={"members":[row(1,10,"profile_missing"), row(2,20,"incomplete_provider_evidence"),
            row(3,30,"profile_missing"),row(4,40,"provider_paused"),row(5,50,"profile_missing","trial"),
            row(6,60,"diagnostic_candidate")]}
        self.assertEqual(targets(report,{1:10,2:20,3:31,4:40,5:50,6:60}),[(1,10,"profile_missing"),(2,20,"incomplete_provider_evidence")])
    def test_durable_one_attempt_per_member_even_primary_changes(self):
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d)
            a=Attempts(folder)
            self.assertTrue(a.claim(1,10))
            self.assertFalse(a.claim(1,11))
            a.finish(1,"dm_unavailable")
            self.assertTrue(Attempts(folder).attempted(1))
            self.assertFalse(Attempts(folder).claim(1,10))
            self.assertTrue(a.claim(2,20))
            self.assertFalse(Attempts(folder).claim(2,20))
    def test_message_is_optional_primary_only(self):
        for expected in ("RuneProfile is optional","/rank","16 eligible","primary account","in-clan alts"):
            self.assertIn(expected,MESSAGE)
