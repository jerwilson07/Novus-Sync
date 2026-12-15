import unittest
from unittest.mock import patch,AsyncMock
from types import SimpleNamespace as Obj
from tempfile import TemporaryDirectory
from pathlib import Path
import time
from aiohttp import web
from aiohttp.test_utils import TestClient,TestServer
from cp_cohort_pilot import attach_cohort,PATH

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
