import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from aiohttp import web, ClientSession
from aiohttp.test_utils import TestServer
from cryptography.exceptions import InvalidTag
from contributions_recovery_bundle import (
    canonical, create, verify, retain, directory, target_for, configuration,
    GUILD_ID, GROUP_ID, ROLE_IDS, ROLE_NAMES,
)
from contributions_recovery_exchange import attach_routes, exchange, PATH
import hashlib

SCOPE="a"*64
KEY=bytes(range(32))
TOKEN="b"*64

def role_snapshot():
    doc={"schema_version":1,"guild_id":str(GUILD_ID),"fetched_members":1,
         "catalogue":{n:{"id":str(r)} for n,r in zip(ROLE_NAMES,ROLE_IDS)},
         "assignments":[]}
    return {"snapshot":doc,"sha256":hashlib.sha256(canonical(doc)).hexdigest()}

def fixture(root):
    sync=root/"sync";apex=root/"apex"
    sync.mkdir();apex.mkdir()
    sources={"wom_multi.db":sync/"wom_multi.db"}
    source=sqlite3.connect(sources["wom_multi.db"])
    source.execute("PRAGMA journal_mode=WAL")
    source.execute("CREATE TABLE links (discord_id INTEGER)")
    source.execute("CREATE TABLE alt_links (discord_id INTEGER)")
    source.execute("CREATE TABLE guild_configs (guild_id INTEGER,group_id INTEGER)")
    source.execute("INSERT INTO guild_configs VALUES (?,?)",(GUILD_ID,GROUP_ID))
    source.execute("INSERT INTO links VALUES (123)")
    source.commit()
    ap={"review.sqlite3":apex/"review.sqlite3","manual_achievements.sqlite3":apex/"manual_achievements.sqlite3"}
    with sqlite3.connect(ap["review.sqlite3"]) as db:
        db.execute("CREATE TABLE reviewed_points (event_key TEXT, discord_id INTEGER, category TEXT, direction INTEGER, points INTEGER, revision INTEGER, occurred_at INTEGER, policy_version TEXT)")
        db.execute("CREATE TABLE reviewed_submissions (event_key TEXT, state TEXT, revision INTEGER)")
        db.execute("CREATE TABLE reviewed_proposals (event_key TEXT, revision INTEGER, evidence_ref TEXT)")
        db.execute("CREATE TABLE reviewed_unlock_acquisitions (event_key TEXT, revision INTEGER, acquired_at INTEGER, evidence_ref TEXT)")
        db.execute("INSERT INTO reviewed_points(points) VALUES (42)")
    with sqlite3.connect(ap["manual_achievements.sqlite3"]) as db:
        db.execute("CREATE TABLE manual_achievement_claims (proof TEXT)")
        db.execute("INSERT INTO manual_achievement_claims VALUES ('secret-proof')")
    return sync,apex,sources,ap,source

class BundleTests(unittest.TestCase):
    def test_independent_verified_copy_and_wrong_scope_key_and_tampering(self):
        with tempfile.TemporaryDirectory() as temp:
            sync,apex,sources,ap,db=fixture(Path(temp))
            try:
                outgoing=directory(sync,"outgoing",require_mount=False)
                incoming=directory(apex,"incoming",require_mount=False)
                path,receipt=create(outgoing,sources,KEY,"sync",SCOPE,role_snapshot=role_snapshot())
                self.assertEqual(receipt["sqlite_verified"],1)
                import shutil
                staged=incoming/"staged.nrb"
                shutil.copyfile(path,staged)
                result=retain(staged,incoming,KEY,"sync",SCOPE)
                self.assertEqual(receipt,result)
                self.assertEqual(verify(target_for(incoming,"sync",SCOPE),KEY,"sync",SCOPE),result)
                self.assertEqual(db.execute("SELECT discord_id FROM links").fetchall(),[(123,)])
                self.assertTrue(sources["wom_multi.db"].with_name("wom_multi.db-wal").exists())
                self.assertNotIn(b"SQLite format 3",path.read_bytes())
                for key,scope in [(b"x"*32,SCOPE),(KEY,"c"*64)]:
                    with self.assertRaises(InvalidTag):verify(path,key,"sync",scope)
                damaged=bytearray(path.read_bytes());damaged[-1]^=1
                corrupt=incoming/"bad.nrb";corrupt.write_bytes(damaged)
                with self.assertRaises(InvalidTag):retain(corrupt,incoming,KEY,"sync",SCOPE)
                self.assertEqual(verify(target_for(incoming,"sync",SCOPE),KEY,"sync",SCOPE),result)
                self.assertEqual(create(outgoing,sources,KEY,"sync",SCOPE,role_snapshot=None),(path,receipt))
            finally:db.close()

    def test_config_and_missing_db_or_role_fail_closed(self):
        self.assertIsNone(configuration({}))
        env={"NOVUS_RECOVERY_EXCHANGE_ENABLED":"true","NOVUS_RECOVERY_SCOPE":SCOPE,
             "NOVUS_RECOVERY_TOKEN":TOKEN,"NOVUS_RECOVERY_KEY":KEY.hex()}
        self.assertEqual(configuration(env),(SCOPE,TOKEN,KEY))
        with self.assertRaises(ValueError):configuration({**env,"other_secret":TOKEN})
        with tempfile.TemporaryDirectory() as temp:
            sync,apex,sources,ap,db=fixture(Path(temp))
            try:
                outgoing=directory(sync,"outgoing",require_mount=False)
                with self.assertRaises(ValueError):create(outgoing,sources,KEY,"sync",SCOPE)
                self.assertFalse(target_for(outgoing,"sync",SCOPE).exists())
                with self.assertRaises(ValueError):create(outgoing,{},KEY,"apex",SCOPE)
                with sqlite3.connect(ap["review.sqlite3"]) as broken:
                    broken.execute("DROP TABLE reviewed_proposals")
                with self.assertRaisesRegex(ValueError,"schema mismatch"):
                    create(outgoing,ap,KEY,"apex",SCOPE)
                self.assertFalse(target_for(outgoing,"apex",SCOPE).exists())
            finally:db.close()

class ExchangeTests(unittest.IsolatedAsyncioTestCase):
    async def test_reciprocal_exchange_and_replay(self):
        with tempfile.TemporaryDirectory() as temp:
            sync,apex,sources,ap,db=fixture(Path(temp))
            try:
                calls=[]
                async def roles():
                    calls.append(1)
                    return role_snapshot()
                app=web.Application(client_max_size=8192)
                attach_routes(app,(SCOPE,TOKEN,KEY),sync,sources,roles,require_mount=False)
                async with TestServer(app) as server:
                    url=str(server.make_url(PATH))
                    async with ClientSession() as client:
                        async with client.get(url) as resp:
                            self.assertEqual(resp.status,404)
                        async with client.get(url,headers={"Authorization":"Bearer "+TOKEN,
                                            "X-Novus-Recovery-Scope":"c"*64}) as resp:
                            self.assertEqual(resp.status,404)
                    first=await exchange((SCOPE,TOKEN,KEY),apex,ap,url=url,require_mount=False)
                    second=await exchange((SCOPE,TOKEN,KEY),apex,ap,url=url,require_mount=False)
                    self.assertEqual(first,second)
                    self.assertEqual(calls,[1])
                    self.assertEqual(first["apex"]["sqlite_verified"],2)
                    self.assertEqual(first["sync"]["role_snapshot_sha256"],role_snapshot()["sha256"])
                    self.assertTrue(target_for(directory(sync,"incoming",require_mount=False),"apex",SCOPE).is_file())
                    self.assertTrue(target_for(directory(apex,"incoming",require_mount=False),"sync",SCOPE).is_file())
            finally:db.close()
