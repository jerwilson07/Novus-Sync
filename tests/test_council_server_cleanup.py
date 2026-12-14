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
