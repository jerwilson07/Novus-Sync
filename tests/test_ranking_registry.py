import unittest
from types import SimpleNamespace as Obj
from ranking_registry import build_registry,GROUP_ID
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
