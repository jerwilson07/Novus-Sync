import unittest
from types import SimpleNamespace
from cogs.ticket_introduction import metadata, suffix_for, ticket_name, MISC, LEARN, RAID_ELDER, introduction_for

class TicketIntroductionTests(unittest.TestCase):
    def test_ticket_metadata(self):
        self.assertEqual(metadata("Ticket #239 - Type: <:staff:123> Become Staff - Created by: <@12345>"), ("239", "become staff", 12345))
        self.assertIsNone(metadata("Ticket #239 - Type: Support"))
    def test_suffixes(self):
        self.assertEqual(suffix_for(MISC,"become staff"),"staff")
        self.assertEqual(suffix_for(LEARN,"hard mode theatre of blood"),"hmt")
        self.assertEqual(suffix_for(LEARN,"cm cox"),"cmcox")
        self.assertIsNone(suffix_for(LEARN,"support"))
    def test_display_name(self):
        member=SimpleNamespace(display_name="Vecs | Alt",name="example",id=123)
        self.assertEqual(ticket_name("240",member,"hmt"),"240-vecs-alt-hmt")

    def test_raid_elder_introduction(self):
        intro = introduction_for(RAID_ELDER, "raid elder")
        self.assertEqual(intro[1], "Raid Elder Application")
        self.assertIn("**trial teaching runs**", intro[3])
        self.assertIn("**spectated and evaluated**", intro[3])
        self.assertIsNone(introduction_for(LEARN, "tfa"))
