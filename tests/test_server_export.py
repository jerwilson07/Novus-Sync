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


class RosterExportTests(unittest.TestCase):
    def test_role_coverage_and_linked_accounts(self):
        from cogs.server_export_cog import roster_inventory, ROLE_IDS, EVENTS_ROLE_ID
        def member(mid, roles, bot=False):
            return SimpleNamespace(id=mid, display_name=f"Player {mid}", nick=f"RSN {mid}", bot=bot,
                roles=[SimpleNamespace(id=r, name=str(r)) for r in roles])
        members = [member(1,[ROLE_IDS["member"],EVENTS_ROLE_ID]),
                   member(2,[ROLE_IDS["trial member"]]),
                   member(3,[ROLE_IDS["member"],ROLE_IDS["trial member"],EVENTS_ROLE_ID]),
                   member(4,[ROLE_IDS["verified"]]),member(5,[ROLE_IDS["member"]],True)]
        links = {1:{"primary":[{"rsn":"Main","wom_id":"101"}],"alternates":[{"rsn":"Alt","wom_id":"102"}]}}
        result=roster_inventory(members,links)
        self.assertEqual(result["events_coverage"]["all_eligible"],{"total":3,"with_events":2,"without_events":1})
        self.assertEqual(result["events_coverage"]["member"]["total"],2)
        self.assertEqual(result["events_coverage"]["trial_member"]["total"],2)
        self.assertEqual(result["members"][0]["linked_primary"][0]["rsn"],"Main")
        self.assertEqual(result["members"][0]["linked_alternates"][0]["rsn"],"Alt")
        self.assertFalse(result["members"][1]["events_role"])
        self.assertEqual(result["members"][1]["linked_primary"],[])
        with self.assertRaises(ValueError):
            roster_inventory([members[0],members[0]],links)

    def test_read_only_link_snapshot_scoped_to_guild(self):
        import sqlite3
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from cogs.server_export_cog import read_link_snapshot
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"wom_multi.db"
            with sqlite3.connect(path) as db:
                for table in ("links","alt_links"):
                    db.execute(f"CREATE TABLE {table} (guild_id INTEGER,discord_id INTEGER,rsn TEXT,wom_id INTEGER)")
                db.execute("INSERT INTO links VALUES (?,?,?,?)",(GUILD_ID,1,"Main",42))
                db.execute("INSERT INTO links VALUES (?,?,?,?)",(999,1,"Other guild",99))
                db.execute("INSERT INTO alt_links VALUES (?,?,?,?)",(GUILD_ID,1,"Alt",43))
            self.assertEqual(read_link_snapshot(path,GUILD_ID),{1:{"primary":[{"rsn":"Main","wom_id":"42"}],"alternates":[{"rsn":"Alt","wom_id":"43"}]}})
            with self.assertRaises(sqlite3.OperationalError):
                read_link_snapshot(Path(tmp)/"missing.db",GUILD_ID)


class ChannelCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_channel_type_does_not_abort_export(self):
        from unittest.mock import AsyncMock, patch
        from cogs import server_export_cog as export
        raw = [{"id":"123","type":0},{"id":"456","type":20,"name":"private unknown"}]
        http = SimpleNamespace(get_all_guild_channels=AsyncMock(return_value=raw))
        guild = SimpleNamespace(id=GUILD_ID,_state=SimpleNamespace(http=http),
            fetch_channels=AsyncMock(side_effect=export.discord.InvalidData("Unknown channel type 20")))
        def factory(**kwargs):
            return SimpleNamespace(id=int(kwargs["data"]["id"]))
        with patch("discord.channel._guild_channel_factory", side_effect=lambda typ: (factory if typ==0 else None,typ)):
            channels, unsupported = await export.fetch_export_channels(guild)
        self.assertEqual([ch.id for ch in channels],[123])
        self.assertEqual(unsupported,{"20":1})
        http.get_all_guild_channels.assert_awaited_once_with(GUILD_ID)

    async def test_normal_inventory_uses_public_api(self):
        from unittest.mock import AsyncMock
        from cogs.server_export_cog import fetch_export_channels
        channel=object()
        guild=SimpleNamespace(fetch_channels=AsyncMock(return_value=[channel]))
        self.assertEqual(await fetch_export_channels(guild),([channel],{}))


class RecoveryInventoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_export_reuses_complete_member_fetch_and_holds_missing_role_catalogue(self):
        from unittest.mock import AsyncMock, patch
        from rank_recovery_snapshot import TRACKED, verify_snapshot
        from cogs import server_export_cog as export
        roles=[SimpleNamespace(id=rid,name=name,position=i,managed=False) for i,(name,rid) in enumerate(TRACKED.items())]
        roles.append(SimpleNamespace(id=export.EVENTS_ROLE_ID,name="Events",position=50,managed=False))
        by_id={r.id:r for r in roles}
        member=SimpleNamespace(id=1,display_name="Fixture",nick="Fixture",bot=False,
                               roles=[by_id[TRACKED["member"]],by_id[TRACKED["ascendant"]]])
        former=SimpleNamespace(id=2,display_name="Former",nick=None,bot=False,
                               roles=[by_id[TRACKED["paladin"]]])
        async def fetch_members(*,limit):
            self.assertIsNone(limit)
            yield member
            yield former
        guild=SimpleNamespace(id=export.GUILD_ID,member_count=2,get_role=by_id.get,
                              fetch_members=fetch_members,fetch_roles=AsyncMock(return_value=roles))
        with patch("cogs.server_export_cog.read_link_snapshot",return_value={}):
            result=await export.add_roster_inventory({},guild,"unused")
            self.assertEqual(verify_snapshot(result["rank_recovery_snapshot"])["tracked_members"],2)
            self.assertEqual(len(result["member_roster"]["members"]),1)
            guild.fetch_roles.assert_awaited_once()
            guild.fetch_roles.return_value=[r for r in roles if r.id!=TRACKED["ascendant"]]
            result=await export.add_roster_inventory({},guild,"unused")
            self.assertIsNone(result["rank_recovery_snapshot"])
            self.assertEqual(len(result["member_roster"]["members"]),1)
