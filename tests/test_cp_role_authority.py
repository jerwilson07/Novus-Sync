import unittest
from cp_role_authority import role_owner,legacy_tenure_writes,NOVUS_GUILD_ID

class AuthorityTests(unittest.TestCase):
    def test_default_unchanged(self):
        self.assertTrue(legacy_tenure_writes(NOVUS_GUILD_ID,{}))
        self.assertEqual(role_owner({}),"sync")
    def test_apex_owns_tenure_only_for_novus(self):
        env={"CP_TENURE_ROLE_OWNER":"apex"}
        self.assertFalse(legacy_tenure_writes(NOVUS_GUILD_ID,env))
        self.assertTrue(legacy_tenure_writes(1,env))
    def test_typo_fails_closed(self):
        env={"CP_TENURE_ROLE_OWNER":"APEX"}
        self.assertEqual(role_owner(env),"hold")
        self.assertFalse(legacy_tenure_writes(NOVUS_GUILD_ID,env))
