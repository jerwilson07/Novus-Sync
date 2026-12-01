import unittest
from types import SimpleNamespace as Obj
from cogs.tasks_cog import has_verifiable_wom_roster,is_mapped_tenure_role,NOVUS_GUILD_ID
from novus_roles import ROLE_IDS

class MembershipRosterValidationTests(unittest.TestCase):
    def test_structural_and_identity_validation(self):
        row={"player":{"id":1,"username":"vecs"}}
        data={"id":25802,"memberCount":1,"memberships":[row]}
        self.assertTrue(has_verifiable_wom_roster(data,25802))
        self.assertFalse(has_verifiable_wom_roster(data,999))
        self.assertFalse(has_verifiable_wom_roster({**data,"memberCount":2}))
        self.assertFalse(has_verifiable_wom_roster({**data,"memberships":[{}]}))
        self.assertFalse(has_verifiable_wom_roster({**data,"memberCount":2,"memberships":[row,row]}))
    def test_role_identity_survives_rename(self):
        guild=Obj(id=NOVUS_GUILD_ID)
        self.assertTrue(is_mapped_tenure_role(guild,"squire",Obj(id=ROLE_IDS["squire"],name="Renamed")))
        self.assertFalse(is_mapped_tenure_role(guild,"squire",Obj(id=123,name="Squire")))
        self.assertFalse(is_mapped_tenure_role(guild,"squire",Obj(id=ROLE_IDS["member"],name="Squire")))
