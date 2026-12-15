import unittest
from trial_ticket_topic import trial_ticket_identity, trial_ticket_topic


class TrialTicketTopicTests(unittest.TestCase):
    def test_both_topic_formats_preserve_kind_owner_episode(self):
        for kind,legacy in (("application","raidtrial-review"),("support","trial-support")):
            expected=(kind,123456789012345678,42)
            self.assertEqual(trial_ticket_identity(f"novus-{legacy}:{expected[1]}:42"),expected)
            self.assertEqual(trial_ticket_identity(trial_ticket_topic(*expected)),expected)

    def test_reject_invalid_identity(self):
        self.assertIsNone(trial_ticket_identity("Novus Trial Ticket | Membership Application | Owner: <@123> | Trial: 0"))
        self.assertIsNone(trial_ticket_identity("novus-raidtrial-review:123:42 trailing"))
        self.assertIsNone(trial_ticket_identity("Novus Ticket | Membership Application | Owner: <@123>"))
        with self.assertRaises(ValueError):
            trial_ticket_topic("support",123,0)
