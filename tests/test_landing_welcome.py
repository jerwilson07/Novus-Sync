import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from cogs import landing_welcome_cog as w


class LandingWelcomeTests(unittest.TestCase):
    def test_card_dimensions_and_original_asset(self):
        icon = io.BytesIO()
        Image.new("RGB", (256, 256), (220, 140, 30)).save(icon, format="PNG")
        card = w.render_card(icon.getvalue(), "Vecs", 246)
        with Image.open(card) as img:
            self.assertEqual(img.size, (600, 240))
            self.assertEqual(img.getpixel((105, 120)), (220, 140, 30))

    def test_card_includes_actual_member_avatar(self):
        icon = io.BytesIO()
        avatar = io.BytesIO()
        Image.new("RGB", (256, 256), (220, 140, 30)).save(icon, format="PNG")
        Image.new("RGB", (256, 256), (50, 100, 220)).save(avatar, format="PNG")
        with Image.open(w.render_card(icon.getvalue(), "Vecs", 246, avatar.getvalue())) as img:
            self.assertEqual(img.size, (600, 240))
            self.assertEqual(img.getpixel((87, 120)), (220, 140, 30))
            avatar_pixels = [x for x in range(200, 570)
                             if img.getpixel((x, 120)) == (50, 100, 220)]
            self.assertGreater(len(avatar_pixels), 60)
            self.assertGreater(min(avatar_pixels), 200)
            # The identity group, not the username alone, is centered.
            name_pixels = [x for x in range(200, 570)
                           if any(img.getpixel((x, y)) == (240, 245, 250)
                                  for y in range(95, 145))]
            self.assertTrue(name_pixels)
            self.assertLess(abs((min(avatar_pixels) + max(name_pixels)) / 2 - 384.5), 8)
            self.assertGreater(min(name_pixels) - max(avatar_pixels), 8)

    def test_welcome_lines_rotate(self):
        lines = [w.welcome_text(i, "<@123>") for i in range(len(w.WELCOME_LINES))]
        self.assertEqual(len(set(lines)), 8)
        self.assertTrue(all("<@123>" in s and "Novus" in s for s in lines))
        self.assertEqual(w.welcome_text(8, "<@123>"), lines[0])

    def test_preview_and_live_reservations_are_isolated_and_idempotent(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(w, "DB", str(Path(folder) / "test.db")):
            self.assertEqual(w.reserve("preview", "preview"), 0)
            self.assertIsNone(w.reserve("preview", "preview"))
            w.record("preview", 123)
            self.assertEqual(w.reserve("first-join", "live"), 0)
            self.assertEqual(w.reserve("second-join", "live"), 1)
            self.assertIsNone(w.reserve("first-join", "live"))

    def test_official_icon_uses_canonical_asset_not_guild_icon(self):
        icon = io.BytesIO()
        Image.new("RGB", (32, 32), (220, 140, 30)).save(icon, format="PNG")
        with patch.object(w, "asset_for", return_value=None), patch.object(w.requests, "get") as get:
            get.return_value.content = icon.getvalue()
            self.assertEqual(w.official_welcome_icon(), icon.getvalue())
            get.assert_called_once_with(w.ARTWORK_URLS["icon"], timeout=15)
            get.return_value.raise_for_status.assert_called_once()

    def test_official_icon_local_override(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "official.png"
            Image.new("RGB", (32, 32), (220, 140, 30)).save(path)
            with patch.object(w, "asset_for", return_value=path), patch.object(w.requests, "get") as get:
                self.assertEqual(w.official_welcome_icon(), path.read_bytes())
                get.assert_not_called()
