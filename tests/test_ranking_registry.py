import unittest
from types import SimpleNamespace as Obj
from ranking_registry import build_registry,build_contributions_snapshot,GROUP_ID
from novus_roles import GUILD_ID,ROLE_IDS

def member(*names):
    return Obj(bot=False,roles=[Obj(id=ROLE_IDS[name]) for name in names])

class RankingRegistryTests(unittest.TestCase):
    def setUp(self):
        self.group={"id":GROUP_ID,"memberCount":5,"memberships":[
            {"player":{"id":i,"username":name}} for i,name in [(1,"New Name"),(2,"Clan Alt"),(3,"Recycled"),(4,"Friend"),(5,"Trial")]]}
        self.members={11:member("member"),12:member("member"),13:member("member","clan friend"),14:member("trial member")}
        self.guild=Obj(id=GUILD_ID,chunked=True,get_member=self.members.get)
        self.primary=[(11,"Old Name",1),(12,"Recycled",99),(13,"Friend",4),(14,"Trial",5)]
    def test_eligible_main_and_alt(self):
        doc=build_registry(self.group,self.primary,[(11,"Clan Alt",2),(12,"Recycled",3)],self.guild,now=123)
        self.assertEqual(doc["generated_at"],123)
        self.assertEqual([(r["rsn"],r["discord_id"]) for r in doc["accounts"]],[("New Name",11),("Clan Alt",11)])
    def test_invalid_roster(self):
        with self.assertRaises(ValueError):
            build_registry({**self.group,"memberCount":6},self.primary,[],self.guild)
        self.guild.chunked=False
        with self.assertRaises(ValueError):
            build_registry(self.group,self.primary,[],self.guild)
    def test_duplicate_identity(self):
        with self.assertRaises(ValueError):
            build_registry(self.group,self.primary,[(11,"Old Name",1)],self.guild)
    def test_departed_alt_excluded(self):
        self.assertEqual(len(build_registry(self.group,self.primary,[(11,"Gone",90)],self.guild)["accounts"]),1)

    def test_canonical_display_spelling_keeps_stable_id(self):
        doc=build_registry(self.group,self.primary,[(11,"Clan Alt",2)],self.guild,
                           spelling_resolver=lambda did,player:player["username"].upper())
        self.assertEqual([(r["rsn"],r["wom_username"],r["wom_id"]) for r in doc["accounts"]],
                         [("NEW NAME","New Name",1),("CLAN ALT","Clan Alt",2)])
        with self.assertRaises(ValueError):
            build_registry(self.group,self.primary,[],self.guild,spelling_resolver=lambda did,player:"Unrelated")

    def test_contributions_full_roster_and_minimized_links(self):
        self.members[14]=member("member","trial member")
        doc=build_contributions_snapshot(self.group,self.primary,[(11,"Clan Alt",2)],self.guild,now=123)
        self.assertEqual(doc["schema_version"],2)
        self.assertEqual(doc["generated_at"],123)
        self.assertEqual(len(doc["roster"]),5)
        self.assertEqual(doc["links"],[{"wom_id":1,"discord_id":11,"primary":True},
                                      {"wom_id":2,"discord_id":11,"primary":False}])
        self.assertEqual(doc["active_discord_ids"],[11])
        self.assertEqual(doc["trial_discord_ids"],[])
        self.assertEqual(doc["ineligible_wom_ids"],[4,5])
        self.assertNotIn(3,doc["ineligible_wom_ids"]) # recycled name remains unresolved

    def test_contributions_member_missing_primary_unresolved(self):
        doc=build_contributions_snapshot(self.group,self.primary,[(12,"Recycled",3)],self.guild,now=123)
        self.assertNotIn(3,doc["ineligible_wom_ids"])
        self.assertNotIn(3,[row["wom_id"] for row in doc["links"]])

    def test_contributions_duplicate_link_fails_closed(self):
        with self.assertRaises(ValueError):
            build_contributions_snapshot(self.group,self.primary,[(12,"Clan Alt",1)],self.guild)

    def test_trial_cp_identity_separate_from_member_registry(self):
        doc=build_contributions_snapshot(self.group,self.primary,[],self.guild)
        self.assertEqual(doc["trial_discord_ids"],[14])
        self.assertEqual(doc["active_discord_ids"],[11])
        self.assertIn({"wom_id":5,"discord_id":14,"primary":True},doc["links"])
        self.assertNotIn(5,doc["ineligible_wom_ids"])
        self.assertNotIn(14,[a["discord_id"] for a in build_registry(self.group,self.primary,[],self.guild)["accounts"]])

    def test_trial_alt_requires_current_primary(self):
        primary=[r for r in self.primary if r[0]!=14]
        doc=build_contributions_snapshot(self.group,primary,[(14,"Trial",5)],self.guild)
        self.assertEqual(doc["trial_discord_ids"],[])
        self.assertNotIn(5,[r["wom_id"] for r in doc["links"]])
        self.assertNotIn(5,doc["ineligible_wom_ids"])

    def test_trial_role_transition_keeps_identity_without_overlap(self):
        before=build_contributions_snapshot(self.group,self.primary,[],self.guild)
        self.members[14]=member("member")
        after=build_contributions_snapshot(self.group,self.primary,[],self.guild)
        self.assertIn(14,before["trial_discord_ids"])
        self.assertNotIn(14,after["trial_discord_ids"])
        self.assertIn(14,after["active_discord_ids"])
        self.assertEqual(before["links"],after["links"])
        self.members[14]=member("trial member","clan friend")
        rejected=build_contributions_snapshot(self.group,self.primary,[],self.guild)
        self.assertNotIn(14,rejected["trial_discord_ids"])
        self.assertIn(5,rejected["ineligible_wom_ids"])

    def test_existing_rsn_verification_precedes_cp_membership(self):
        self.members[14]=member("verified")
        verified=build_contributions_snapshot(self.group,self.primary,[],self.guild)
        self.assertIn(5,verified["ineligible_wom_ids"])
        self.assertNotIn(14,verified["trial_discord_ids"])
        self.assertNotIn(14,verified["active_discord_ids"])
        self.members[14]=member("verified","trial member")
        trial=build_contributions_snapshot(self.group,self.primary,[],self.guild)
        self.assertIn(14,trial["trial_discord_ids"])
        self.members[14]=member("verified","member")
        full=build_contributions_snapshot(self.group,self.primary,[],self.guild)
        self.assertIn(14,full["active_discord_ids"])
        self.assertNotIn(14,full["trial_discord_ids"])
        self.assertEqual(trial["links"],full["links"])
