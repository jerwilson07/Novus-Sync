import unittest
from types import SimpleNamespace
from novus_roles import ROLE_IDS, canonical_role_names
from cogs.vouches_cog import is_trial, is_staff
from cogs.trial_analytics_cog import roles

class CanonicalTrialRolesTests(unittest.TestCase):
    def test_renamed_roles_keep_identity(self):
        member = SimpleNamespace(bot=False, roles=[
            SimpleNamespace(id=ROLE_IDS["trial member"], name="Renamed"),
            SimpleNamespace(id=ROLE_IDS["verified"], name="Renamed too"),
        ])
        self.assertTrue(is_trial(member))
        self.assertEqual(roles(member), {"trial member", "verified"})
        self.assertEqual(canonical_role_names(member), {"trial member", "verified"})

    def test_name_collision_does_not_grant_access(self):
        member = SimpleNamespace(bot=False, roles=[
            SimpleNamespace(id=1, name="Trial Member"),
            SimpleNamespace(id=2, name="Council"),
        ])
        self.assertFalse(is_trial(member))
        self.assertFalse(is_staff(member))
        self.assertEqual(roles(member), set())
