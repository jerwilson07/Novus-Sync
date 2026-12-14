import unittest
from novus_channels import CREATE_LFG_CHANNEL, SUPPORT_CHANNEL, WELCOME_CHANNELS, RAID_GUIDE_CHANNELS
from novus_brand_palette import BLUE, CHAMPAGNE, DIARY_RED
from novus_live_config import DEFAULTS
from cogs.native_info_cog import build_embed
from cogs.notification_roles_cog import LFG
from native_ticket_policy import SUPPORT_CHANNEL as TICKET_SUPPORT

class SharedConfigurationTests(unittest.TestCase):
    def test_current_destinations(self):
        self.assertEqual(CREATE_LFG_CHANNEL, 1532828125048733777)
        self.assertEqual(SUPPORT_CHANNEL, 1533481323883401216)
        self.assertEqual(LFG, CREATE_LFG_CHANNEL)
        self.assertEqual(TICKET_SUPPORT, SUPPORT_CHANNEL)
        self.assertEqual(WELCOME_CHANNELS["tob-guide"], RAID_GUIDE_CHANNELS["tob"])
        welcome = build_embed("welcome")
        self.assertIn(f"<#{CREATE_LFG_CHANNEL}>", welcome.description)
        self.assertIn(f"<#{SUPPORT_CHANNEL}>", welcome.description)
        self.assertEqual(welcome.color.value, CHAMPAGNE)
    def test_brand_defaults_unchanged(self):
        self.assertEqual((BLUE, CHAMPAGNE, DIARY_RED), (0x00A8E1, 0xD2AA7A, 0xFF626A))
        self.assertEqual(dict(DEFAULTS), {"branding.general_color":"#00A8E1", "branding.admin_color":"#D2AA7A", "branding.diary_color":"#FF626A"})
