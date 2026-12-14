import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock
import discord
from cogs.council_server_cleanup_cog import EVENT_ROLES,readonly_overwrites,private_category_overwrites

class ServerCleanupTests(unittest.TestCase):
    def test_removes_only_create_events(self):
        for name,bits in EVENT_ROLES.values():
            before=discord.Permissions(bits)
            self.assertTrue(before.create_events)
            after=discord.Permissions(bits)
            after.create_events=False
            self.assertEqual({name for name,enabled in before if enabled and not getattr(after,name)},{"create_events"})
    def test_readonly_preserves_other_permissions(self):
        everyone=MagicMock()
        everyone.id=1
        ow=discord.PermissionOverwrite(view_channel=True,add_reactions=True,send_messages_in_threads=True)
        channel=SimpleNamespace(overwrites={everyone:ow})
        guild=SimpleNamespace(id=1,default_role=everyone)
        revised=readonly_overwrites(channel,guild)[everyone]
        self.assertFalse(revised.send_messages)
        self.assertTrue(revised.view_channel)
        self.assertTrue(revised.add_reactions)
        self.assertTrue(revised.send_messages_in_threads)
    def test_unexpected_send_override_blocks(self):
        everyone,other=MagicMock(),MagicMock()
        everyone.id=1
        other.id=2
        channel=SimpleNamespace(overwrites={other:discord.PermissionOverwrite(send_messages=True)})
        with self.assertRaises(ValueError):
            readonly_overwrites(channel,SimpleNamespace(id=1,default_role=everyone))
    def test_private_category_keeps_staff_access(self):
        everyone,staff=MagicMock(),MagicMock()
        overwrites=private_category_overwrites(SimpleNamespace(default_role=everyone),[staff])
        self.assertFalse(overwrites[everyone].view_channel)
        self.assertTrue(overwrites[staff].view_channel)
        self.assertTrue(overwrites[staff].send_messages)


class CleanupInventoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_unrelated_unsupported_type_is_skipped(self):
        from unittest.mock import AsyncMock, patch
        from cogs.council_server_cleanup_cog import cleanup_inventory
        raw=[{"id":"1","type":20,"parent_id":None},{"id":"2","type":0}]
        guild=SimpleNamespace(id=123,_state=SimpleNamespace(http=SimpleNamespace(get_all_guild_channels=AsyncMock(return_value=raw))))
        factory=MagicMock()
        with patch("discord.channel._guild_channel_factory",side_effect=[(None,None),(factory,None)]):
            self.assertEqual(await cleanup_inventory(guild),{2:factory.return_value})
    async def test_unsupported_child_blocks_cleanup(self):
        from unittest.mock import AsyncMock, patch
        from cogs.council_server_cleanup_cog import cleanup_inventory,CATEGORIES
        raw=[{"id":"1","type":20,"parent_id":str(next(iter(CATEGORIES)))}]
        guild=SimpleNamespace(id=123,_state=SimpleNamespace(http=SimpleNamespace(get_all_guild_channels=AsyncMock(return_value=raw))))
        with patch("discord.channel._guild_channel_factory",return_value=(None,None)):
            with self.assertRaisesRegex(ValueError,"targeted cleanup scope"):
                await cleanup_inventory(guild)


class NeutralOverwriteTests(unittest.TestCase):
    def test_empty_default_only_is_removed(self):
        from cogs.council_server_cleanup_cog import remove_neutral_default
        original={1:(0,0),2:(1024,0),3:(0,2048),4:(0,0)}
        self.assertEqual(remove_neutral_default(original,1),{2:(1024,0),3:(0,2048),4:(0,0)})
        self.assertIn(1,original)
    def test_explicit_default_grant_or_deny_is_protected(self):
        from cogs.council_server_cleanup_cog import remove_neutral_default
        for bits in [(1024,0),(0,2048)]:
            with self.assertRaises(ValueError):
                remove_neutral_default({1:bits},1)
    def test_already_removed_is_idempotent(self):
        from cogs.council_server_cleanup_cog import remove_neutral_default
        self.assertEqual(remove_neutral_default({2:(1024,0)},1),{2:(1024,0)})
