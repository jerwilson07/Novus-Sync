import unittest
import discord
from cogs.redundant_grant_cleanup_cog import simplify,plan_group,serialize,snapshot

SEND=discord.Permissions(send_messages=True).value
VIEW=discord.Permissions(view_channel=True).value
ATTACH=discord.Permissions(attach_files=True).value
MANAGE=discord.Permissions(manage_channels=True).value

class RedundantGrantTests(unittest.TestCase):
    def test_inherited_grant_is_redundant_but_visibility_preserved(self):
        old={(0,2):(SEND|VIEW|MANAGE,0)}
        new,count=simplify(old,{1:SEND|VIEW,2:MANAGE},1,{2})
        self.assertEqual(new,{(0,2):(VIEW|MANAGE,0)})
        self.assertEqual(count,1)
    def test_role_deny_conflict_preserves_allow_for_combined_roles(self):
        old={(0,2):(SEND,0),(0,3):(0,SEND)}
        self.assertEqual(simplify(old,{1:SEND,2:0,3:0},1,{2,3}),(old,0))
    def test_everyone_deny_requires_explicit_allow(self):
        old={(0,1):(0,SEND),(0,2):(SEND,0)}
        self.assertEqual(simplify(old,{1:SEND,2:SEND},1,{2}),(old,0))
    def test_member_overwrites_and_managed_roles_unchanged(self):
        old={(1,4):(SEND,ATTACH),(0,3):(SEND,0),(0,2):(SEND,0)}
        new,count=simplify(old,{1:SEND,2:0,3:0},1,{2})
        self.assertEqual(new,{(1,4):(SEND,ATTACH),(0,3):(SEND,0),(0,2):(0,0)})
        self.assertEqual(count,1)
        self.assertEqual(snapshot({"permission_overwrites":serialize(new)}),new)
    def test_unsynced_child_does_not_become_synced(self):
        parent={"id":"10","permission_overwrites":serialize({(0,2):(0,0)})}
        child={"id":"11","permission_overwrites":serialize({(0,2):(SEND,0)})}
        before,after,count=plan_group([parent,child],{1:SEND,2:0},1,{2})
        self.assertEqual(before,after)
        self.assertEqual(count,0)
    def test_all_combinations_preserve_effective_bits(self):
        import itertools
        roles={1:SEND,2:ATTACH,3:0,4:MANAGE}
        old={(0,2):(SEND|ATTACH,0),(0,3):(SEND,0),(0,4):(0,ATTACH)}
        new,_=simplify(old,roles,1,{2,3,4})
        def effective(overwrites,assigned):
            base=roles[1]
            for rid in assigned: base|=roles[rid]
            allow,deny=overwrites.get((0,1),(0,0))
            base=(base&~deny)|allow
            allow=deny=0
            for rid in assigned:
                a,d=overwrites.get((0,rid),(0,0))
                allow|=a
                deny|=d
            return (base&~deny)|allow
        for size in range(4):
            for assigned in itertools.combinations((2,3,4),size):
                self.assertEqual(effective(old,assigned),effective(new,assigned))
