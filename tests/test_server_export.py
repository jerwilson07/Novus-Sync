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


class PermissionAuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_export_includes_explicit_member_overwrites(self):
        from unittest.mock import AsyncMock, patch
        from cogs import server_export_cog as export

        class FakeRole:
            def __init__(self, rid):
                self.id = rid
                self.name = "Council"
                self.managed = False
                self.position, self.color, self.mentionable, self.hoist, self.tags = 1, "#000000", False, False, None
                self.permissions = export.discord.Permissions(administrator=True)

        class FakeMember:
            def __init__(self, mid, roles):
                self.id, self.roles = mid, roles
                self.guild_permissions = export.discord.Permissions.all()
                self.top_role = roles[-1]

        class FakeChannel:
            def __init__(self, cid, name, target):
                self.id, self.name, self.type = cid, name, "text"
                self.category_id, self.position = None, 0
                self.overwrites = {target: SimpleNamespace(pair=lambda: ([("read_messages", True)], [("send_messages", True)]))}
            def permissions_for(self, target):
                return export.discord.Permissions.all()

        role = FakeRole(next(iter(COUNCIL_IDS)))
        member = FakeMember(42, [role])
        channels = [
            FakeChannel(export.AUDIT_CHANNEL_IDS["general_chat"], "general-chat", member),
            FakeChannel(export.AUDIT_CHANNEL_IDS["general_tickets"], "General-tickets", member),
            FakeChannel(export.AUDIT_CHANNEL_IDS["event_planning"], "📅│events-planning", member),
            FakeChannel(12, "unrelated-private-ticket", member),
        ]
        guild = SimpleNamespace(id=GUILD_ID, name="Novus", roles=[role], emojis=[], stickers=[],
                                fetch_channels=AsyncMock(return_value=channels))
        with patch.object(export.discord, "Role", FakeRole), patch.object(export.discord, "Member", FakeMember), patch.object(export.discord, "TextChannel", FakeChannel):
            result = await export.build_permission_audit(guild, member, member)
        self.assertEqual(len(result["channels"]), 4)
        self.assertEqual(result["event_workflow_channels"]["event_planning"]["channel_id"], str(export.AUDIT_CHANNEL_IDS["event_planning"]))
        record = next(c for c in result["channels"] if c["id"] == str(export.AUDIT_CHANNEL_IDS["event_planning"]))
        self.assertTrue(record["bot_effective_permissions"]["manage_channels"])
        self.assertTrue(record["member_overwrites"][0]["is_event_staff"])
        self.assertEqual(record["member_overwrites"][0]["target_id"], "42")
        self.assertEqual(record["member_overwrites"][0]["deny"], ["send_messages"])
        other = next(c for c in result["channels"] if c["id"] == "12")
        self.assertEqual(other["member_overwrites"][0]["target_id"], "42")
        self.assertNotIn("topic", other)
        self.assertEqual(result["channel_inventory"]["exported"], 4)
        self.assertEqual(result["schema_version"], 3)
        self.assertNotIn("topic", record)
        guild.fetch_channels.assert_awaited_once()
