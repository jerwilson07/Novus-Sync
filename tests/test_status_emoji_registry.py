import unittest
import novus_emojis as emoji
import novus_logging as legacy

class StatusEmojiRegistryTests(unittest.TestCase):
    def test_compatibility_exports(self):
        for name in ("STATUS_X", "STATUS_INCOMPLETE", "STATUS_ATTENTION", "STATUS_PENDING", "STATUS_WARNING", "check", "replace_status_marks"):
            self.assertIs(getattr(legacy, name), getattr(emoji, name))
    def test_semantic_status_preserved(self):
        self.assertEqual(emoji.replace_status_marks("✅ :x: :heavy_multiplication_x: ⚠️ :hourglass_flowing_sand:"), f"{emoji.NOVUS_CHECK} ❌ ✖️ 🟡 ⏳")
        self.assertEqual(emoji.check(), "<a:neoncheck:1575270636455076010>")
