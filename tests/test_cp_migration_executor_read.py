import unittest
from unittest.mock import patch
from aiohttp import web
from aiohttp.test_utils import TestClient,TestServer
from cp_migration_audit import attach_website_readback

class ExecutionReportReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_dedicated_credential_only_reads_retained_report(self):
        env={"CP_MIGRATION_WEB_RUN_ID":"fixture-run","CP_MIGRATION_WEB_TOKEN":"a"*64,
             "CP_MIGRATION_EXECUTOR_READ_TOKEN":"b"*64}
        app=web.Application()
        attach_website_readback(app,"fixture",env)
        async with TestClient(TestServer(app)) as client:
            path="/contributions/council-migration-website"
            headers={"Authorization":"Bearer "+"b"*64,"X-Novus-Probe-Nonce":"0"*32}
            with patch("cp_migration_audit.read_report",return_value={"diagnostic_only":True}):
                response=await client.get(path,headers=headers)
                self.assertEqual(response.status,200)
                self.assertEqual((await response.json())["report"],{"diagnostic_only":True})
                response=await client.get(path,headers={**headers,"X-Novus-Current-Roster":"1"})
                self.assertEqual(response.status,404)
                response=await client.get(path,headers={**headers,"Authorization":"Bearer "+"c"*64})
                self.assertEqual(response.status,404)
    async def test_credential_must_be_independent(self):
        with self.assertRaises(ValueError):
            attach_website_readback(web.Application(),"fixture",{"CP_MIGRATION_WEB_RUN_ID":"fixture-run",
                "CP_MIGRATION_WEB_TOKEN":"a"*64,"CP_MIGRATION_EXECUTOR_READ_TOKEN":"a"*64})
