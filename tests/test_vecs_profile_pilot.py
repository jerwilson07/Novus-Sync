import unittest
from types import SimpleNamespace as NS
from cp_cohort_pilot import vecs_profile_document
from novus_roles import GUILD_ID,ROLE_IDS

class VecsProfileTests(unittest.TestCase):
    def fixture(self):
        did=123456789012345678
        member=NS(id=did,bot=False,roles=[NS(id=ROLE_IDS[x]) for x in ("verified","member","inquisitor")])
        guild=NS(id=GUILD_ID,chunked=True,get_member=lambda uid:member if uid==did else None)
        row={"discord_id":did,"membership":"member","rank":"inquisitor","completed_months":3,"effective_tenure_date":"2026-09-01"}
        group={"memberships":[{"player":{"id":42,"username":"Vecs"}},{"player":{"id":43,"username":"Other"}}]}
        return did,guild,row,group
    def test_one_verified_primary_only(self):
        did,guild,row,group=self.fixture()
        env={"DINK_PILOT_USER_ID":str(did),"DINK_PILOT_RSN":"vecs"}
        result=vecs_profile_document(env,guild,group,[(did,"Vecs",42)],[row],1800000000)
        self.assertEqual(result["roster"],[{"wom_id":42,"rsn":"vecs"}])
        self.assertEqual(result["active_discord_ids"],[did])
        self.assertEqual(result["rank_evidence"][0]["completed_months"],3)
        for primary in ([(did,"Vecs",43)],[(did+1,"Vecs",42)],[(did,"Vecs",42),(did,"Other",43)]):
            with self.assertRaises(ValueError):
                vecs_profile_document(env,guild,group,primary,[row],1800000000)
    def test_mismatched_pilot_identity_refused(self):
        did,guild,row,group=self.fixture()
        with self.assertRaises(ValueError):
            vecs_profile_document({"DINK_PILOT_USER_ID":str(did),"DINK_PILOT_RSN":"Other"},guild,group,[(did,"Vecs",42)],[row],1800000000)

    def test_council_personal_profile_scoped_to_primary(self):
        from cp_cohort_pilot import council_member,personal_profile_document
        did,guild,row,group=self.fixture()
        member=guild.get_member(did)
        self.assertFalse(council_member(guild,did))
        member.roles.append(NS(id=ROLE_IDS["council"]))
        self.assertTrue(council_member(guild,did))
        self.assertFalse(council_member(guild,did+1))
        result=personal_profile_document(guild,group,[(did,"Other",43)],[row],1800000000,did)
        self.assertEqual(result["roster"],[{"wom_id":43,"rsn":"other"}])
        self.assertEqual(result["active_discord_ids"],[did])
        member.roles.append(NS(id=ROLE_IDS["clan friend"]))
        with self.assertRaises(ValueError):
            personal_profile_document(guild,group,[(did,"Other",43)],[row],1800000000,did)
