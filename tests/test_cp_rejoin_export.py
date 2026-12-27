import datetime as dt
import sqlite3
import tempfile
import unittest
from pathlib import Path
from cp_rejoin_evidence import initialize,GUILD_ID,GROUP_ID,stamp
from cp_rejoin_export import read_document

class ExportTests(unittest.TestCase):
    def test_readonly_complete_held_and_stale(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"wom_multi.db"
            now=int(dt.datetime(2026,12,20,tzinfo=dt.timezone.utc).timestamp())
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE guild_configs(guild_id INTEGER,group_id INTEGER)")
                db.execute("INSERT INTO guild_configs VALUES (?,?)",(GUILD_ID,GROUP_ID))
                for t in ("links","alt_links"):
                    db.execute(f"CREATE TABLE {t}(guild_id INTEGER,discord_id INTEGER,wom_id INTEGER)")
                initialize(db.cursor())
                capture=dt.datetime.fromtimestamp(now-30,dt.timezone.utc).isoformat()
                db.execute("INSERT INTO cp_rejoin_capture_state VALUES (1,?)",(capture,))
                for did,wid in [(10,101),(20,102)]:
                    db.execute("INSERT INTO cp_member_rejoin_evidence VALUES (?,?,?,?,?)",(did,wid,capture,capture,"fixture"))
                db.execute("INSERT INTO cp_rejoin_evidence_holds VALUES (?,?,?)",(20,"historical_ownership_or_episode_conflict",capture))
                left=stamp(dt.datetime.fromtimestamp(now-60,dt.timezone.utc))
                for did,wid in [(10,101),(20,102)]:
                    db.execute("INSERT INTO cp_verified_member_departures VALUES (?,?,?,?,?,?,?,?)",
                        (did,wid,left,capture,1,f"[{wid}]",f'[[{wid},"{left}"]]',f"sync:wom-departure:{GUILD_ID}:{did}:{wid}:{left}"))
                grace=stamp(dt.datetime.fromtimestamp(now-10,dt.timezone.utc))
                db.execute("INSERT INTO cp_departure_grace_verifications VALUES (?,?,?)",(10,left,grace))
            result=read_document(path,"a"*32,now)
            self.assertTrue(result["complete"])
            self.assertEqual(result["held_members"],1)
            self.assertEqual(result["schema_version"],2)
            self.assertEqual(result["hold_reasons"],{"historical_ownership_or_episode_conflict":1})
            self.assertEqual(result["recorded_bindings"],0)
            self.assertEqual([r["discord_id"] for r in result["episodes"]],[10])
            self.assertEqual(result["nonce"],"a"*32)
            self.assertNotIn("departures",result)
            v3=read_document(path,"a"*32,now,version=3)
            self.assertEqual(v3["schema_version"],3)
            self.assertEqual(v3["episodes"],result["episodes"])
            self.assertEqual(len(v3["departures"]),1)
            self.assertEqual(v3["departures"][0]["account_ids"],[101])
            self.assertEqual(v3["departures"][0]["account_events"],[[101,left]])
            self.assertEqual(v3["departures"][0]["discord_id"],10)
            self.assertEqual(v3["departures"][0]["verified_at"],grace)
            with self.assertRaises(ValueError):
                read_document(path,"a"*32,now,version=4)
            with self.assertRaises(ValueError):
                read_document(path,"a"*32,now+7300)


class ExportHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_handler_auth_version_and_readonly(self):
        import time
        from types import SimpleNamespace
        from aiohttp import web
        from aiohttp.test_utils import TestClient,TestServer
        from cp_rejoin_export import attach_rejoin_export,PATH

        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"wom_multi.db"
            now=dt.datetime.now(dt.timezone.utc)
            left=stamp(now-dt.timedelta(minutes=2))
            captured=stamp(now-dt.timedelta(seconds=10))
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE guild_configs(guild_id INTEGER,group_id INTEGER)")
                db.execute("INSERT INTO guild_configs VALUES (?,?)",(GUILD_ID,GROUP_ID))
                for t in ("links","alt_links"):
                    db.execute(f"CREATE TABLE {t}(guild_id INTEGER,discord_id INTEGER,wom_id INTEGER)")
                initialize(db.cursor())
                db.execute("INSERT INTO cp_rejoin_capture_state VALUES (1,?)",(captured,))
                db.execute("INSERT INTO cp_verified_member_departures VALUES (?,?,?,?,?,?,?,?)",
                    (10,101,left,captured,1,"[101]",f'[[101,"{left}"]]',f"sync:wom-departure:{GUILD_ID}:10:101:{left}"))
                db.execute("INSERT INTO cp_rejoin_evidence_holds VALUES (?,?,?)",(20,"fixture_hold",captured))
            before=path.read_bytes()
            app=web.Application()
            token="b"*64
            ready=SimpleNamespace(value=True)
            bot=SimpleNamespace(is_ready=lambda:ready.value)
            self.assertTrue(attach_rejoin_export(bot,app,{"CP_REJOIN_EXPORT_ENABLED":"true",
                "CP_REJOIN_EXPORT_TOKEN":token,"NOVUS_DATA_DIR":directory}))
            auth={"Authorization":"Bearer "+token,"X-Novus-Rejoin-Nonce":"a"*32}
            async with TestClient(TestServer(app)) as client:
                for headers,status,url in (({},404,PATH),(dict(auth,Authorization="Bearer wrong"),404,PATH),
                        ({**auth,"X-Novus-Rejoin-Nonce":"bad"},400,PATH),
                        ({**auth,"X-Novus-Rejoin-Version":"4"},400,PATH),(auth,400,PATH+"?extra=1")):
                    async with client.get(url,headers=headers) as response:
                        self.assertEqual(response.status,status)
                        self.assertEqual(response.headers.get("Cache-Control"),"no-store")
                for version in (2,3):
                    async with client.get(PATH,headers={**auth,"X-Novus-Rejoin-Version":str(version)}) as response:
                        self.assertEqual(response.status,200)
                        data=await response.json()
                        self.assertEqual(data["schema_version"],version)
                        self.assertEqual(data["nonce"],"a"*32)
                        self.assertEqual(data["held_members"],1)
                        self.assertLessEqual(abs(data["generated_at"]-int(time.time())),5)
                        if version==3:
                            self.assertEqual(data["departures"][0]["account_ids"],[101])
                        else:
                            self.assertNotIn("departures",data)
                ready.value=False
                async with client.get(PATH,headers=auth) as response:
                    self.assertEqual(response.status,503)
            self.assertEqual(path.read_bytes(),before)
