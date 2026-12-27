import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
from aiohttp import web
from aiohttp.test_utils import TestClient,TestServer
from cp_manual_membership import attach_manual_membership,verified_rank_snapshot
from novus_roles import GUILD_ID,ROLE_IDS

class RankEvidenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.member=NS(id=10,bot=False,roles=[NS(id=ROLE_IDS[n]) for n in ("member","verified","knight","master")])
        self.guild=NS(id=GUILD_ID,chunked=True,members=[self.member],get_member=lambda did:self.member if did==10 else None)
        self.bot=NS(is_ready=lambda:True,get_guild=lambda _:self.guild,get_cog=lambda _:object())
        self.snapshot={"active_discord_ids":[10],"trial_discord_ids":[],"links":[{"discord_id":10,"wom_id":100,"primary":True}]}
        self.rows=[{"discord_id":10,"rank":"knight","completed_months":9,"effective_tenure_date":"2026-03-20"}]
        self.env={"CP_MANUAL_MEMBERSHIP_ENABLED":"true","CP_MANUAL_MEMBERSHIP_TOKEN":"a"*64,
                  "CP_APEX_EVIDENCE_HTTPS_ENABLED":"true","CP_APEX_EVIDENCE_HTTPS_TOKEN":"b"*64}
    async def load(self,guild):
        return {},[],[],int(time.time())
    async def test_rank_scope_and_no_inferred_prestige(self):
        with patch("cp_manual_membership.verified_snapshot",side_effect=lambda *a:dict(self.snapshot)),patch(
                "cp_cohort_pilot.build_rows",return_value=(self.rows,{})):
            doc=verified_rank_snapshot(self.guild,{},[],[],int(time.time()),object(),None)
            self.assertEqual(doc["rank_evidence"][0]["current_rank"],"knight")
            self.assertEqual(doc["rank_evidence"][0]["held_skill_ranks"],["master"])
            self.assertNotIn("ca_tier",doc["rank_evidence"][0])
            with patch("cp_cohort_pilot.build_rows",return_value=([],{})):
                with self.assertRaises(ValueError):verified_rank_snapshot(self.guild,{},[],[],int(time.time()),object(),None)
    async def test_endpoint_scope(self):
        app=web.Application();attach_manual_membership(self.bot,app,self.env,None,self.load)
        async with TestClient(TestServer(app)) as client:
            path="/contributions/rank-evidence"
            with patch("cp_manual_membership.verified_snapshot",side_effect=lambda *a:dict(self.snapshot)),patch(
                    "cp_cohort_pilot.build_rows",return_value=(self.rows,{})),patch("cp_manual_membership.read_links",return_value=([],[])):
                wrong=await client.get(path,headers={"Authorization":"Bearer "+"a"*64})
                self.assertEqual(wrong.status,404)
                right=await client.get(path,headers={"Authorization":"Bearer "+"b"*64})
                self.assertEqual(right.status,200)
                self.assertEqual((await right.json())["rank_evidence"][0]["current_rank"],"knight")
                wrong=await client.get("/contributions/membership",headers={"Authorization":"Bearer "+"b"*64})
                self.assertEqual(wrong.status,404)
    async def test_disabled_and_independent_credential(self):
        app=web.Application()
        attach_manual_membership(self.bot,app,{**self.env,"CP_APEX_EVIDENCE_HTTPS_ENABLED":"false"},None,self.load)
        self.assertNotIn("/contributions/rank-evidence",{r.resource.canonical for r in app.router.routes()})
        with self.assertRaises(ValueError):
            attach_manual_membership(self.bot,web.Application(),{**self.env,"CP_APEX_EVIDENCE_HTTPS_TOKEN":"a"*64},None,self.load)
