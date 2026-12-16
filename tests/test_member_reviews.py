import tempfile
import unittest
from pathlib import Path
from cogs.member_reviews_cog import ReviewStore, disciplinary, THRESHOLD

class MemberReviewTests(unittest.TestCase):
    def test_warnings_do_not_count_and_strikes_are_persistent(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"reviews.db"
            store=ReviewStore(path)
            self.assertEqual(store.record(1,10,"Warning",20,101)["strike_count"],0)
            for case in (2,3,4):
                row=store.record(case,10,"Strike",20,100+case)
                self.assertEqual(row["strike_count"],case-1)
                self.assertEqual(disciplinary("Strike",row["strike_count"]),case==4)
            store=ReviewStore(path)
            self.assertEqual(store.strikes(10),THRESHOLD)
            self.assertEqual(store.strikes(11),0)
            self.assertEqual(store.record(4,10,"Strike",20,104)["strike_count"],3)
            self.assertEqual(store.record(5,10,"Warning",20,105)["strike_count"],3)
            self.assertFalse(disciplinary("Warning",3))
            self.assertEqual(len(store.pending()),5)
            store.notified(4,999)
            self.assertEqual(len(store.pending()),4)

    def test_commands_only_accept_member(self):
        from cogs.member_reviews_cog import MemberReviews
        for command in (MemberReviews.warn, MemberReviews.strike):
            self.assertEqual([param.name for param in command.parameters], ["member"])
            self.assertTrue(command.parameters[0].required)
