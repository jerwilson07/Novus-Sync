import unittest
from cogs.neutral_role_cleanup_cog import plan_empty_entries,verify_only_empty_removed
from cogs.redundant_grant_cleanup_cog import serialize

def channel(cid,overwrites):
    return {"id":str(cid),"permission_overwrites":serialize(overwrites)}

class NeutralRoleTests(unittest.TestCase):
    def test_only_eligible_empty_role_entries_removed(self):
        old={(0,1):(0,0),(0,2):(0,0),(0,3):(1024,0),(0,4):(0,2048),(1,5):(0,0),(0,6):(0,0)}
        before,after,blocked=plan_empty_entries([channel(10,old),channel(11,old)],{2,3,4})
        self.assertFalse(blocked)
        self.assertEqual(after[10],{k:v for k,v in old.items() if k!=(0,2)})
        self.assertEqual(after[10],after[11])
        verify_only_empty_removed(before[10],after[10],{2,3,4})
    def test_customized_channel_does_not_become_synced(self):
        old={(0,2):(1024,0)}
        child={**old,(0,3):(0,0)}
        before,after,blocked=plan_empty_entries([channel(10,old),channel(11,child)],{2,3})
        self.assertTrue(blocked)
        self.assertEqual(before,after)
    def test_nonzero_and_member_removals_rejected(self):
        for key,value in [((0,2),(1024,0)),((0,2),(0,2048)),((1,2),(0,0)),((0,3),(0,0))]:
            with self.assertRaises(ValueError):
                verify_only_empty_removed({key:value},{},{2})
    def test_permission_change_is_rejected(self):
        with self.assertRaises(ValueError):
            verify_only_empty_removed({(0,2):(0,0)},{(0,2):(1024,0)},{2})
