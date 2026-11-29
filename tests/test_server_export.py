import unittest
from types import SimpleNamespace
from cogs.server_export_cog import authorized, GUILD_ID, COUNCIL_IDS, channel_record

class ServerExportTests(unittest.TestCase):
    def test_council_only_and_guild_scoped(self):
        for role_id in COUNCIL_IDS:
            self.assertTrue(authorized(GUILD_ID, [role_id]))
            self.assertFalse(authorized(1, [role_id]))
        self.assertFalse(authorized(GUILD_ID, [1532830960062693396]))
        self.assertFalse(authorized(GUILD_ID, []))

    def test_channel_excludes_personal_overwrites_and_topics(self):
        target = object()
        channel = SimpleNamespace(id=1, name="test", type="text", category_id=2,
                                  position=0, topic="private", overwrites={target: object()})
        result = channel_record(channel)
        self.assertEqual(result["role_overwrites"], [])
        self.assertNotIn("topic", result)
        self.assertEqual(result["id"], "1")
        self.assertEqual(result["category_id"], "2")
