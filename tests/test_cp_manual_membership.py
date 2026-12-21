import unittest
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock,patch
from aiohttp import web
from aiohttp.test_utils import TestClient,TestServer
from cp_manual_membership import verified_snapshot,attach_manual_membership,PATH,ACHIEVEMENT_PATH
from novus_roles import GUILD_ID,ROLE_IDS
from ranking_registry import GROUP_ID
import time

def member(did,*roles):
    return Obj(id=did,bot=False,roles=[Obj(id=ROLE_IDS[r]) for r in roles])

class ManualMembershipTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.group={"id":GROUP_ID,"memberCount":5,"memberships":[{"player":{"id":i,"username":n}} for i,n in enumerate(("Main","Alt","Trial","No Verify","Friend"),1)]}
        members={10:member(10,"member","verified"),20:member(20,"trial member","verified"),30:member(30,"member"),40:member(40,"member","verified","clan friend")}
        self.guild=Obj(id=GUILD_ID,chunked=True,members=list(members.values()),get_member=members.get)
        self.primary=[(10,"Main",1),(20,"Trial",3),(30,"No Verify",4),(40,"Friend",5)]
        self.alts=[(10,"Alt",2)]

    def test_full_roster_primary_only_strict_roles(self):
        result=verified_snapshot(self.guild,self.group,self.primary,self.alts,100)
        self.assertEqual(result["active_discord_ids"],[10])
        self.assertEqual(result["trial_discord_ids"],[20])
        self.assertEqual(result["links"],[{"wom_id":1,"discord_id":10,"primary":True},{"wom_id":3,"discord_id":20,"primary":True}])
        self.assertEqual(len(result["roster"]),5)
        with self.assertRaises(ValueError):
            verified_snapshot(self.guild,self.group,self.primary,self.alts+[(30,"Alt",1)],100)

    async def test_auth_and_fresh_snapshot(self):
        bot=Obj(is_ready=lambda:True,get_guild=lambda _:self.guild)
        load=AsyncMock(return_value=(self.group,self.primary,self.alts,int(time.time())))
        app=web.Application()
        self.assertFalse(attach_manual_membership(bot,app,{},"unused",load))
        token="a"*64
        env={"CP_MANUAL_MEMBERSHIP_ENABLED":"true","CP_MANUAL_MEMBERSHIP_TOKEN":token}
        with self.assertRaises(ValueError):
            attach_manual_membership(bot,app,env|{"CP_COHORT_PILOT_TOKEN":token},"unused",load)
        attach_manual_membership(bot,app,env,"unused",load)
        with patch("cp_manual_membership.read_links",return_value=(self.primary,self.alts)):
            async with TestClient(TestServer(app)) as client:
                self.assertEqual((await client.get(PATH)).status,404)
                load.assert_not_awaited()
                r=await client.get(PATH,headers={"Authorization":"Bearer "+token})
                self.assertEqual(r.status,200)
                self.assertEqual(r.headers["Cache-Control"],"no-store")
                self.assertEqual((await r.json())["active_discord_ids"],[10])
                self.assertEqual((await client.get(PATH+"?x=1",headers={"Authorization":"Bearer "+token})).status,400)

    async def test_self_achievement_scope_and_auth(self):
        did=123456789012345678
        m=member(did,"member","verified")
        self.guild.members=[m]
        self.guild.get_member=lambda uid: m if uid==did else None
        self.guild.fetch_member=AsyncMock(return_value=m)
        self.primary=[(did,"Main",1)]
        self.alts=[(did,"Alt",2)]
        bot=Obj(is_ready=lambda:True,get_guild=lambda _:self.guild)
        load=AsyncMock(return_value=(self.group,self.primary,self.alts,int(time.time())))
        app=web.Application()
        token="a"*64
        attach_manual_membership(bot,app,{"CP_MANUAL_MEMBERSHIP_ENABLED":"true","CP_MANUAL_MEMBERSHIP_TOKEN":token},"unused",load)
        headers={"Authorization":"Bearer "+token,"X-Novus-Member-User":str(did),"X-Novus-Probe-Nonce":"b"*32}
        with patch("cp_manual_membership.read_links",return_value=(self.primary,self.alts)), patch("cp_cohort_pilot.vecs_achievement_document",new=AsyncMock(return_value={"username":"Main"})) as lookup:
            async with TestClient(TestServer(app)) as client:
                self.assertEqual((await client.get(ACHIEVEMENT_PATH)).status,404)
                self.assertEqual((await client.get(ACHIEVEMENT_PATH,headers={**headers,"X-Novus-Probe-Nonce":"bad"})).status,400)
                r=await client.get(ACHIEVEMENT_PATH,headers=headers)
                self.assertEqual(r.status,200)
                self.assertEqual(await r.json(),{"nonce":"b"*32,"discord_id":did,"wom_id":1,"evidence":{"username":"Main"}})
                lookup.assert_awaited_once_with(bot,"Main")
                self.assertEqual((await client.get(ACHIEVEMENT_PATH,headers={**headers,"X-Novus-Member-User":str(did+1)})).status,503)
                self.assertEqual(lookup.await_count,1)
