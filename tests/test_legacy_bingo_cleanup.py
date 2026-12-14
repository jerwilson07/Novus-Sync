import unittest
from cogs.legacy_bingo_cleanup_cog import (
    NAME, STAFF_CATEGORY, ROLE_PERMISSIONS, expected_overwrites, snapshot, GUILD_ID,
)

class BingoRestorationTests(unittest.TestCase):
    def test_original_private_channel(self):
        self.assertEqual(NAME, "🎲│bingo-planning")
        self.assertEqual(STAFF_CATEGORY, 1532825689299091697)
        expected = expected_overwrites()
        self.assertIs(expected[GUILD_ID].view_channel, False)
        self.assertIs(expected[1532830960062693396].view_channel, True)
        self.assertIs(expected[1533587986204069908].view_channel, True)
        self.assertIs(expected[1555579727031435436].manage_messages, True)
        self.assertIs(expected[1555579727031435436].pin_messages, True)
        self.assertEqual(set(snapshot(expected)), set(ROLE_PERMISSIONS))
