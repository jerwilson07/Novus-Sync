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
        self.members={11:member("member","verified"),12:member("member","verified"),13:member("member","clan friend"),14:member("trial member","verified")}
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
        self.assertEqual(doc["ineligible_wom_ids"],[]) # conflicting role assignments are unresolved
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
        self.members[14]=member("member","verified")
        after=build_contributions_snapshot(self.group,self.primary,[],self.guild)
        self.assertIn(14,before["trial_discord_ids"])
        self.assertNotIn(14,after["trial_discord_ids"])
        self.assertIn(14,after["active_discord_ids"])
        self.assertEqual(before["links"],after["links"])
        self.members[14]=member("trial member","clan friend")
        rejected=build_contributions_snapshot(self.group,self.primary,[],self.guild)
        self.assertNotIn(14,rejected["trial_discord_ids"])
        self.assertNotIn(5,rejected["ineligible_wom_ids"])

    def test_unverified_member_or_trial_is_unresolved_not_guest(self):
        for status in ("member","trial member"):
            self.members[14]=member(status)
            doc=build_contributions_snapshot(self.group,self.primary,[],self.guild)
            self.assertNotIn(14,doc["active_discord_ids"]+doc["trial_discord_ids"])
            self.assertNotIn(5,doc["ineligible_wom_ids"])
            self.assertNotIn(5,[r["wom_id"] for r in doc["links"]])
        self.assertEqual([r["discord_id"] for r in doc["links"]],[11])

    def test_missing_count_duplicate_name_and_invalid_id_withhold_roster(self):
        import copy
        for kind in ("missing-count","duplicate-name","invalid-id"):
            group=copy.deepcopy(self.group)
            if kind=="missing-count":
                del group["memberCount"]
            elif kind=="duplicate-name":
                group["memberships"][1]["player"]["username"]="New_Name"
            else:
                group["memberships"][1]["player"]["id"]=-1
            with self.subTest(kind=kind),self.assertRaises(ValueError):
                build_contributions_snapshot(group,self.primary,[],self.guild)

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


class MembershipHTTPSRegistryTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_default_and_separate_credential(self):
        from unittest.mock import AsyncMock,patch
        from cogs.ranking_registry_cog import setup
        bot=Obj(add_cog=AsyncMock())
        with patch.dict("os.environ",{},clear=True):
            await setup(bot)
        bot.add_cog.assert_not_awaited()
        for token in ("", "x"*64, "a"*64):
            env={"CP_MEMBERSHIP_HTTPS_ENABLED":"true","CP_MEMBERSHIP_HTTPS_TOKEN":token,
                 "RANKING_REGISTRY_TOKEN":"a"*64}
            with patch.dict("os.environ",env,clear=True):
                with self.assertRaises(ValueError):
                    await setup(bot)
        bot.add_cog.assert_not_awaited()

    async def test_dedicated_listener_only_membership_route(self):
        from unittest.mock import AsyncMock,patch
        from cogs.ranking_registry_cog import setup,MembershipHTTPSCog
        bot=Obj(add_cog=AsyncMock(),is_ready=lambda:False)
        env={"CP_MEMBERSHIP_HTTPS_ENABLED":"true","CP_MEMBERSHIP_HTTPS_TOKEN":"a"*64}
        with patch.dict("os.environ",env,clear=True):
            await setup(bot)
        cog=bot.add_cog.await_args.args[0]
        self.assertIsInstance(cog,MembershipHTTPSCog)
        self.assertEqual(cog.port,8094)
        with patch("aiohttp.web.TCPSite") as site:
            site.return_value.start=AsyncMock()
            await cog.cog_load()
            try:
                paths={r.resource.canonical for r in cog.runner.app.router.routes()}
                self.assertEqual(paths,{"/contributions/membership"})
            finally:
                await cog.cog_unload()

    async def test_missing_or_wrong_token_never_reads_snapshot(self):
        from aiohttp import web
        from cogs.ranking_registry_cog import MembershipHTTPSCog
        bot=Obj(is_ready=lambda:False)
        cog=MembershipHTTPSCog(bot,"a"*64,8094,contributions_enabled=True)
        for supplied in ("","Bearer "+"b"*64):
            with self.assertRaises(web.HTTPNotFound):
                await cog.contributions_membership(Obj(headers={"Authorization":supplied}))
        with self.assertRaises(web.HTTPServiceUnavailable):
            await cog.contributions_membership(Obj(headers={"Authorization":"Bearer "+"a"*64}))


class ExternalTrialRegistryTests(unittest.TestCase):
    def test_external_trial_remains_separate_from_roster(self):
        group={"id":GROUP_ID,"memberCount":1,"memberships":[{"player":{"id":1,"username":"Main"}}]}
        members={11:member("member","verified"),14:member("trial member","verified")}
        guild=Obj(id=GUILD_ID,chunked=True,get_member=members.get)
        primary=[(11,"Main",1),(14,"Trial",5)]
        profile={"discord_id":14,"wom_id":5,"rsn":"Trial"}
        doc=build_contributions_snapshot(group,primary,[],guild,external_trial_profiles=[profile])
        self.assertEqual(doc["roster"],[{"wom_id":1,"rsn":"Main"}])
        self.assertEqual(doc["external_trial_accounts"],[{"wom_id":5,"rsn":"Trial"}])
        self.assertEqual(doc["trial_discord_ids"],[14])
        self.assertEqual(doc["active_discord_ids"],[11])
        self.assertIn({"discord_id":14,"wom_id":5,"primary":True},doc["links"])
        self.assertEqual(build_contributions_snapshot(group,primary,[],guild)["trial_discord_ids"],[])
        members[14]=member("member","verified")
        with self.assertRaises(ValueError):
            build_contributions_snapshot(group,primary,[],guild,external_trial_profiles=[profile])
        members[14]=member("trial member","verified")
        with self.assertRaises(ValueError):
            build_contributions_snapshot(group,primary,[(11,"Trial",5)],guild,external_trial_profiles=[profile])
        with self.assertRaises(ValueError):
            build_contributions_snapshot(group,primary,[],guild,external_trial_profiles=[dict(profile,rsn="Main")])
