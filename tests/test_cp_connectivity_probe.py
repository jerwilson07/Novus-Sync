import unittest
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock,patch
from aiohttp import web
from aiohttp.test_utils import TestClient,TestServer
from novus_roles import GUILD_ID,ROLE_IDS
from cp_connectivity_probe import attach_probe,PATH

class ConnectivityProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_aggregate_only_and_authentication(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp)/"wom_multi.db").touch()
            def member(*roles):
                return Obj(bot=False,roles=[Obj(id=ROLE_IDS[r]) for r in roles])
            rows={10:member("verified","member"),20:member("verified","trial member"),
                  30:member("member"),40:member("verified","member","trial member")}
            guild=Obj(id=GUILD_ID,get_member=rows.get)
            bot=Obj(is_ready=lambda:True,get_guild=lambda _:guild)
            loader=AsyncMock(return_value=({},[(10,"a",1),(20,"b",2),(30,"c",3),(40,"d",4)],[(10,"alt",5)],int(time.time())))
            env={"CP_CONNECTIVITY_PILOT_ENABLED":"true","CP_CONNECTIVITY_PILOT_TOKEN":"a"*64,"NOVUS_DATA_DIR":tmp}
            app=web.Application()
            with patch("cp_connectivity_probe.evidence_loader",return_value=loader),patch("cp_connectivity_probe.build_feed_snapshot",return_value={"accounts":[{"wom_id":i} for i in range(1,6)]}):
                attach_probe(bot,app,env)
                async with TestClient(TestServer(app)) as client:
                    response=await client.get(PATH)
                    self.assertEqual(response.status,404)
                    loader.assert_not_awaited()
                    headers={"Authorization":"Bearer "+"a"*64,"X-Novus-Probe-Nonce":"b"*32}
                    response=await client.get(PATH,headers=headers)
                    self.assertEqual(response.status,200)
                    data=await response.json()
                    self.assertEqual(set(data),{"schema_version","nonce","generated_at","members","trials","linked_accounts"})
                    self.assertEqual((data["members"],data["trials"],data["linked_accounts"]),(1,1,3))
                    self.assertEqual(response.headers["Cache-Control"],"no-store")
                    self.assertEqual((await client.get(PATH+"?extra=1",headers=headers)).status,400)
                    self.assertEqual((await client.head(PATH,headers=headers)).status,405)
            with self.assertRaises(ValueError):
                attach_probe(bot,web.Application(),dict(env,DINK_REGISTRY_KEY="a"*64))
            disabled=web.Application()
            attach_probe(bot,disabled,{})
            self.assertEqual(len(list(disabled.router.routes())),0)
