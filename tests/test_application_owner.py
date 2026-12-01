import unittest
from cogs.application_cog import choose_application_owner

class ApplicationOwnerTests(unittest.TestCase):
    def test_existing_applicant_survives_invitation(self):
        self.assertEqual(choose_application_owner([1,2],saved_id=1,topic_id=1),1)
        self.assertIsNone(choose_application_owner([2],saved_id=1))
        self.assertIsNone(choose_application_owner([1,2],saved_id=1,topic_id=2))

    def test_new_ticket_requires_unambiguous_owner(self):
        self.assertEqual(choose_application_owner([1]),1)
        self.assertIsNone(choose_application_owner([1,2]))
        self.assertIsNone(choose_application_owner([1,2],topic_id=1))
        self.assertEqual(choose_application_owner([1,2],topic_id=1,trusted_opening=True),1)
        self.assertIsNone(choose_application_owner([1,2],topic_id=3,trusted_opening=True))
