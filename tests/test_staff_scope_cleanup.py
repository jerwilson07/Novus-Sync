import unittest
import discord
from cogs.staff_scope_cleanup_cog import ORIGINAL,REMOVE,restricted_permissions

class StaffScopeTests(unittest.TestCase):
    def test_only_two_administration_bits_removed(self):
        before=discord.Permissions(ORIGINAL)
        after=restricted_permissions()
        self.assertEqual({name for name,enabled in before if enabled and not getattr(after,name)},set(REMOVE))
        self.assertEqual(after.value & ~before.value,0)
    def test_ordinary_moderation_preserved(self):
        before=discord.Permissions(ORIGINAL)
        after=restricted_permissions()
        for name in ("view_channel","send_messages","read_message_history","manage_messages","manage_threads","kick_members","ban_members","moderate_members","manage_nicknames","create_events","manage_events","mention_everyone","move_members","mute_members","deafen_members","view_audit_log"):
            self.assertEqual(getattr(after,name),getattr(before,name),name)
        self.assertTrue(after.manage_messages)
        self.assertTrue(after.create_events)
        self.assertTrue(after.manage_events)
