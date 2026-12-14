import unittest
from novus_emojis import EMOJIS, EMOJI_DATA, emoji_parts
from novus_roles import NOVUS_CHECK
from native_ticket_policy import RAID_ICONS
from cogs.native_info_cog import build_embed, RANK_SECTIONS
from cogs.notification_roles_cog import GROUPS

class NovusEmojiTests(unittest.TestCase):
    def test_same_canonical_icons_across_panels(self):
        self.assertEqual(NOVUS_CHECK, EMOJIS["neoncheck"])
        self.assertEqual(RAID_ICONS["cox"], "<:cox:1581514640800620696>")
        self.assertIn(EMOJIS["cox"], build_embed("reqs").description)
        self.assertIn(EMOJIS["squire"], build_embed("ranks").description)
        self.assertIn(EMOJIS["raid_elder"], build_embed("welcome").description)
        self.assertEqual(emoji_parts("cox"), ("cox", 1581514640800620696))
        for _, _, rows in GROUPS.values():
            for _, _, name, eid in rows:
                if eid is not None:
                    self.assertEqual(emoji_parts(name.lower()), (name, eid))
        self.assertEqual(len({entry[1] for entry in EMOJI_DATA.values()}), len(EMOJI_DATA))
