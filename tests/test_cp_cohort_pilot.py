import unittest
from unittest.mock import patch,AsyncMock
from types import SimpleNamespace as Obj
from tempfile import TemporaryDirectory
from pathlib import Path
import time
from aiohttp import web
from aiohttp.test_utils import TestClient,TestServer
from cp_cohort_pilot import attach_cohort,PATH,COUNCIL_AUDIT_PATH,primary_issue
from novus_roles import ROLE_IDS

class CohortPilotTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_scope_and_response(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp)/"wom_multi.db").touch()
            env={"CP_COHORT_PILOT_ENABLED":"true","CP_COHORT_PILOT_TOKEN":"a"*64,"NOVUS_DATA_DIR":tmp}
            rows=[{"discord_id":10,"membership":"member","rank":"paladin","completed_months":18,"effective_tenure_date":"2025-06-14"}]
            loader=AsyncMock(return_value=({},[],[],int(time.time())))
            bot=Obj(is_ready=lambda:True,get_guild=lambda _:object(),get_cog=lambda _:object())
            app=web.Application()
            with patch("cp_cohort_pilot.evidence_loader",return_value=loader),patch("cp_cohort_pilot.build_rows",return_value=(rows,{"member":0,"trial":1})):
                attach_cohort(bot,app,env)
                async with TestClient(TestServer(app)) as client:
                    self.assertEqual((await client.get(PATH)).status,404)
                    loader.assert_not_awaited()
                    headers={"Authorization":"Bearer "+"a"*64,"X-Novus-Probe-Nonce":"b"*32}
                    response=await client.get(PATH,headers=headers)
                    self.assertEqual(response.status,200)
                    self.assertEqual((await response.json())["rows"],rows)
                    self.assertEqual(response.headers["Cache-Control"],"no-store")
                    self.assertEqual((await client.get(PATH+"?x=1",headers=headers)).status,400)
            with self.assertRaises(ValueError):
                attach_cohort(bot,web.Application(),dict(env,CP_CONNECTIVITY_PILOT_TOKEN="a"*64))

    def test_primary_reason_uses_stable_wom_ids(self):
        roster={20,21}
        self.assertEqual(primary_issue(10,[],roster,roster),"primary_missing")
        self.assertEqual(primary_issue(10,[(10,"Name",None)],roster,roster),"primary_invalid")
        self.assertEqual(primary_issue(10,[(10,"Name",99)],roster,roster),"primary_outside_roster")
        self.assertEqual(primary_issue(10,[(10,"Name",20)],roster,{21}),"primary_not_eligible")
        self.assertEqual(primary_issue(10,[(10,"Name",20),(10,"Other",21)],roster,roster),"primary_ambiguous")
        self.assertIsNone(primary_issue(10,[(10,"Previous name",20)],roster,roster))

    async def test_audit_requires_fresh_council_roles_and_scoped_route(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp)/"wom_multi.db").touch()
            env={"CP_COHORT_PILOT_ENABLED":"true","CP_COUNCIL_RANK_PILOT_ENABLED":"true",
                 "CP_COHORT_PILOT_TOKEN":"a"*64,"NOVUS_DATA_DIR":tmp}
            stamp=int(time.time())
            loader=AsyncMock(return_value=({},[],[],stamp))
            council=Obj(bot=False,roles=[Obj(id=ROLE_IDS["council"])])
            outsider=Obj(bot=False,roles=[])
            guild=Obj(fetch_member=AsyncMock(return_value=outsider))
            bot=Obj(is_ready=lambda:True,get_guild=lambda _:guild,get_cog=lambda _:object())
            issue={"discord_id":123456789012345678,"membership":"trial","issue":"trial_start_unverified"}
            def build(*args,audit=None):
                if audit is not None: audit.append(issue)
                return [],{"member":0,"trial":0}
            app=web.Application()
            with patch("cp_cohort_pilot.evidence_loader",return_value=loader),patch("cp_cohort_pilot.read_links",return_value=([],[])),patch("cp_cohort_pilot.build_rows",side_effect=build):
                attach_cohort(bot,app,env)
                async with TestClient(TestServer(app)) as client:
                    self.assertEqual((await client.get(COUNCIL_AUDIT_PATH)).status,404)
                    headers={"Authorization":"Bearer "+"a"*64,"X-Novus-Probe-Nonce":"b"*32,"X-Novus-Council-User":"123456789012345678"}
                    self.assertEqual((await client.get(COUNCIL_AUDIT_PATH,headers=headers)).status,404)
                    loader.assert_not_awaited()
                    guild.fetch_member.side_effect=[council,outsider,council,council]
                    self.assertEqual((await client.get(COUNCIL_AUDIT_PATH,headers=headers)).status,404)
                    result=await client.get(COUNCIL_AUDIT_PATH,headers=headers)
                    self.assertEqual(result.status,200)
                    data=await result.json()
                    self.assertEqual(data,{"schema_version":1,"nonce":"b"*32,"generated_at":stamp,"issues":[issue]})
                    self.assertEqual(result.headers["Cache-Control"],"no-store")
                    ordinary=await client.get(PATH,headers=headers)
                    self.assertEqual(ordinary.status,200)
                    self.assertNotIn("issues",await ordinary.json())
