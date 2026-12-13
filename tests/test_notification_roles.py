import unittest
from cogs.notification_roles_cog import GROUPS, delta, panel, CYAN, CHANNEL
class NotificationRoleTests(unittest.TestCase):
    def test_allowlist(self):
        ids=[r[1] for _,_,rows in GROUPS.values() for r in rows]
        self.assertEqual(len(ids),17)
        self.assertEqual(len(set(ids)),17)
        self.assertEqual(GROUPS["raids"][2][0][3],1581514640800620696)
        self.assertEqual(CHANNEL,1532961221698129990)
    def test_delta_preserves_unrelated_roles(self):
        self.assertEqual(delta({1,2,99},{2,3},{1,2,3}),({3},{1}))
        self.assertEqual(delta({1,99},set(),{1,2}),(set(),{1}))
        with self.assertRaises(ValueError):
            delta({1},{99},{1,2})
    def test_panels_cyan(self):
        for key in GROUPS:
            self.assertEqual(panel(key).colour.value,CYAN)
