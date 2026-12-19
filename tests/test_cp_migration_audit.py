import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from cp_migration_audit import score,report_summary,store_report,gather_member,AWAKENED

def sample():
    return {"diagnostic_only":True,"items":[
        {"id":21295,"name":"infernal cape"},{"id":21295,"name":"infernal cape"},
        {"id":27255,"name":"menaphite ornament kit"},{"id":1,"name":"purifying sigil"},
        {"id":2,"name":"infernal cape"}],
        "completed_tasks":sorted(AWAKENED|{"the vi jad challenge"}),
        "ca_tier":"Grandmaster","updated_at":"2026-12-18T12:00:00",
        "timestamp_kind":"timezone_unspecified","observed_at":"2026-12-19T18:00:00+00:00"}

class AuditTests(unittest.TestCase):
    def test_positive_dedupe_and_current_policy(self):
        result=score(sample(),6)
        self.assertEqual(result["provider_candidate_cp"],1900)
        self.assertEqual(result["candidate_rank"],"inquisitor")
        self.assertEqual(result["positive_achievements"]["menaphite ornament kit"],50)
        self.assertIn("radiant oathplate",result["unverified_achievements"])
        self.assertFalse(result["final_placement_ready"])
        self.assertEqual(score(sample(),1)["candidate_rank"],"duellist")
        self.assertEqual(score(sample(),0)["candidate_rank"],"squire")
    def test_missing_never_assigned(self):
        s=report_summary([{"status":"profile_missing"},{"status":"diagnostic_candidate","candidate_rank":"duellist"}],1,5)
        self.assertEqual(s["diagnostic_rank_distribution"]["squire"],0)
        self.assertEqual(s["unresolved_primary_members"],1)
        self.assertEqual(s["final_placements"],0)
        self.assertFalse(s["ledger_reconciled"])
    def test_private_report_no_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            store_report(root,"20261219-audit1",{"test":True})
            file=root/"cp_migration_audit"/"20261219-audit1.json"
            self.assertEqual(json.loads(file.read_text()),{"test":True})
            self.assertEqual(file.stat().st_mode&0o077,0)
            with self.assertRaises(FileExistsError):
                store_report(root,"20261219-audit1",{"test":False})
    def test_provider_missing_pause_and_unverified(self):
        class Cog:
            def __init__(self,status): self.status=status; self.calls=[]
            async def audit_request(self,rsn,suffix):
                self.calls.append((rsn,suffix));return {},self.status
        for status,expected in ((404,"profile_missing"),(429,"provider_paused"),(403,"provider_paused"),(500,"provider_unavailable")):
            cog=Cog(status)
            result=asyncio.run(gather_member(cog,"Vecs",6,None))
            self.assertEqual(result,{"status":expected})
            self.assertEqual(len(cog.calls),1)
        cog=Cog(200)
        result=asyncio.run(gather_member(cog,"Vecs",6,lambda *a,**kw: sample()))
        self.assertEqual(result["candidate_rank"],"inquisitor")
        self.assertEqual(len(cog.calls),3)
        self.assertEqual(asyncio.run(gather_member(cog,"Vecs",None,None)),{"status":"rank_or_tenure_missing"})

class ReadbackStorageTests(unittest.TestCase):
    def test_readback_scope_stale_and_permissions(self):
        from cp_migration_audit import read_report,POLICY_COMMIT
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            doc={"policy_commit":POLICY_COMMIT,"diagnostic_only":True,"started_at":1,
                 "roster_revalidated_at":2,"summary":{"authorized_role_changes":0,"final_placements":0},
                 "members":[],"unlinked_members":[]}
            store_report(root,"20261219-audit1",doc)
            self.assertEqual(read_report(root,"20261219-audit1",2),doc)
            with self.assertRaises(ValueError):
                read_report(root,"20261219-audit1",90000)
            with self.assertRaises(ValueError):
                read_report(root,"../invalid",2)
            file=root/"cp_migration_audit"/"20261219-audit1.json"
            file.chmod(0o644)
            with self.assertRaises(ValueError):
                read_report(root,"20261219-audit1",2)

class WebsiteScopeTests(unittest.IsolatedAsyncioTestCase):
    async def test_website_token_and_nonce_scope(self):
        from aiohttp import web
        from aiohttp.test_utils import TestClient,TestServer
        from cp_migration_audit import attach_website_readback,POLICY_COMMIT
        import time
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);now=int(time.time())
            doc={"policy_commit":POLICY_COMMIT,"diagnostic_only":True,"started_at":now,
                 "roster_revalidated_at":now,"summary":{"authorized_role_changes":0,"final_placements":0},
                 "members":[],"unlinked_members":[]}
            store_report(root,"20261219-audit1",doc)
            app=web.Application()
            attach_website_readback(app,root,{"CP_MIGRATION_WEB_RUN_ID":"20261219-audit1","CP_MIGRATION_WEB_TOKEN":"a"*64})
            async with TestClient(TestServer(app)) as c:
                path="/contributions/council-migration-website"
                self.assertEqual((await c.get(path)).status,404)
                self.assertEqual((await c.get(path,headers={"Authorization":"Bearer "+"b"*64,"X-Novus-Probe-Nonce":"c"*32})).status,404)
                self.assertEqual((await c.get(path,headers={"Authorization":"Bearer "+"a"*64})).status,404)
                headers={"Authorization":"Bearer "+"a"*64,"X-Novus-Probe-Nonce":"c"*32}
                response=await c.get(path,headers=headers)
                self.assertEqual(response.status,200)
                self.assertEqual(response.headers["Cache-Control"],"no-store")
                self.assertEqual((await response.json())["report"],doc)
                self.assertEqual((await c.get(path+"?run=other",headers=headers)).status,404)
