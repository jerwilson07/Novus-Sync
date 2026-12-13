import unittest
from novus_logging import _replace_cox_fields

class ExportEmojiTests(unittest.TestCase):
    def test_exact_replacement(self):
        old = {"content":"<:cox:1579020583470104626> <:tfa:1577916989454811240>", "emoji":{"id":"1579020583470104626","name":"cox"}, "url":"https://cdn.discordapp.com/emojis/1579020583470104626.png"}
        new = _replace_cox_fields(old)
        self.assertEqual(new["emoji"]["id"],"1581514640800620696")
        self.assertIn("<:cox:1581514640800620696>",new["content"])
        self.assertIn("<:tfa:1577916989454811240>",new["content"])
        self.assertIn("1581514640800620696.png",new["url"])
        self.assertEqual(_replace_cox_fields(new),new)
