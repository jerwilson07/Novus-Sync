import unittest
import tempfile
import time
from pathlib import Path
from aiohttp import web
from aiohttp.test_utils import TestClient,TestServer
from cp_migration_audit import attach_website_readback,store_report,refresh_id,POLICY_COMMIT

class ExecutionReportReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_dedicated_credential_only_reads_retained_report(self):
        env={"CP_MIGRATION_WEB_RUN_ID":"fixture-run","CP_MIGRATION_WEB_TOKEN":"a"*64,
             "CP_MIGRATION_EXECUTOR_READ_TOKEN":"b"*64}
        temporary=tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root=Path(temporary.name)
        now=int(time.time())
        def report(stamp):
            return {"policy_commit":POLICY_COMMIT,"diagnostic_only":True,
                    "started_at":stamp,"roster_revalidated_at":stamp,
                    "summary":{"authorized_role_changes":0,"final_placements":0},
                    "members":[],"unlinked_members":[]}
        store_report(root,"fixture-run",report(now-60))
        expected=report(now-1)
        store_report(root,refresh_id("fixture-run",now),expected)
        store_report(root,refresh_id("other-run",now),report(now))
        app=web.Application()
        attach_website_readback(app,root,env)
        async with TestClient(TestServer(app)) as client:
            path="/contributions/council-migration-website"
            headers={"Authorization":"Bearer "+"b"*64,"X-Novus-Probe-Nonce":"0"*32}
            response=await client.get(path,headers=headers)
            self.assertEqual(response.status,200)
            packet=await response.json()
            self.assertEqual(set(packet),{"nonce","generated_at","report"})
            self.assertEqual(packet["report"],expected)
            response=await client.get(path,headers={**headers,"X-Novus-Current-Roster":"1"})
            self.assertEqual(response.status,404)
            response=await client.get(path,headers={**headers,"Authorization":"Bearer "+"c"*64})
            self.assertEqual(response.status,404)
    async def test_credential_must_be_independent(self):
        with self.assertRaises(ValueError):
            attach_website_readback(web.Application(),"fixture",{"CP_MIGRATION_WEB_RUN_ID":"fixture-run",
                "CP_MIGRATION_WEB_TOKEN":"a"*64,"CP_MIGRATION_EXECUTOR_READ_TOKEN":"a"*64})
