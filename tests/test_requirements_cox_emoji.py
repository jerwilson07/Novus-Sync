import unittest
from native_ticket_policy import RAID_ICONS


class RequirementsEmojiTests(unittest.TestCase):
    def test_current_cox_emoji(self):
        self.assertEqual(RAID_ICONS['cox'], '<:cox:1581514640800620696>')
