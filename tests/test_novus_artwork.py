"""Protect the approved artwork and palette from accidental regression."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from novus_artwork import ARTWORK_URLS, DEFAULT_ASSETS, asset_for, novus_icon_url
from novus_brand_palette import BLUE, CHAMPAGNE, DIARY_RED


class ArtworkBrandingTests(unittest.TestCase):
    def test_canonical_palette(self):
        self.assertEqual((BLUE, CHAMPAGNE, DIARY_RED), (0x00A8E1, 0xD2AA7A, 0xFF626A))

    def test_local_membership_artwork(self):
        with patch.dict("os.environ", {"NOVUS_REQS_ART": DEFAULT_ASSETS["reqs"],
                                       "NOVUS_TRIAL_ART": DEFAULT_ASSETS["trial"]}):
            for key in ("reqs", "trial"):
                path = asset_for(key)
                self.assertIsNotNone(path)
                self.assertEqual(path.name, DEFAULT_ASSETS[key])

    def test_canonical_hosted_artwork(self):
        self.assertTrue(ARTWORK_URLS["icon"].endswith("/assets/Novus_Animated.webp"))
        self.assertTrue(ARTWORK_URLS["banner"].endswith("/assets/Novus_Animated_Banner.webp"))
        self.assertEqual(novus_icon_url(None), ARTWORK_URLS["icon"])
        guild = SimpleNamespace(icon=SimpleNamespace(url="https://example.test/clan-icon.webp"))
        self.assertEqual(novus_icon_url(guild), guild.icon.url)
