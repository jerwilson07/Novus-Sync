"""Producer side of the shared Apex/Sync schema-2 contract."""
import json
import sqlite3
import unittest
from datetime import datetime,timezone
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import Mock,AsyncMock,patch
from aiohttp import web
from aiohttp.test_utils import TestClient,TestServer
from novus_roles import ROLE_IDS,GUILD_ID
from ranking_registry import GROUP_ID,build_contributions_snapshot
from ranking_rank_evidence import build_rank_evidence,prestige_kc_evidence
from cogs.ranking_registry_cog import ApexEvidenceHTTPSCog,MembershipHTTPSCog

def member(*roles):
    return Obj(bot=False,roles=[Obj(id=ROLE_IDS[r]) for r in roles])

def fixture():
    return json.loads((Path(__file__).parent/"fixtures"/"cp_membership_contract_v2.json").read_text())

class WireContractTests(unittest.IsolatedAsyncioTestCase):
    def test_producer_matches_shared_fixture(self):
        expected=fixture()
        now=datetime.fromtimestamp(expected["generated_at"],timezone.utc)
        group={"id":GROUP_ID,"memberCount":4,"memberships":[
            {"player":{"id":r["wom_id"],"username":r["rsn"]}} for r in expected["roster"]]}
        members={10:member("verified","member","paladin","master"),
                 20:member("verified","trial member"),30:member("verified","clan friend")}
        guild=Obj(id=GUILD_ID,chunked=True,get_member=members.get)
        primary=[(10,"Member",1),(20,"Trial",5),(30,"Guest",3)]
        alts=[(10,"Clan Alt",2)]
        result=build_contributions_snapshot(group,primary,alts,guild,now=expected["generated_at"],
            external_trial_profiles=[{"discord_id":20,"wom_id":5,"rsn":"Trial"}])
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE trial_analytics_episodes(episode_id INTEGER,guild_id INTEGER,discord_id INTEGER,wom_id INTEGER,started_at TEXT,entry_source TEXT,ended_at TEXT);
            CREATE TABLE trial_kc_start_dates(episode_id INTEGER,started_at TEXT);
            CREATE TABLE trial_kc_pathways(episode_id INTEGER,pathway TEXT);
            CREATE TABLE trial_deadline_extensions(episode_id INTEGER,base_deadline TEXT,deadline TEXT);
            CREATE TABLE runeprofile_snapshots(wom_id INTEGER,rsn TEXT,tier TEXT,points INTEGER,checked_at TEXT,status TEXT);""")
        db.execute("INSERT INTO trial_analytics_episodes VALUES(7,?,20,5,'2026-12-10T15:00:00+00:00','role_event',NULL)",(GUILD_ID,))
        db.execute("INSERT INTO trial_kc_pathways VALUES(7,'raidtrial')")
        db.execute("INSERT INTO runeprofile_snapshots VALUES(1,'Member','Master',1800,'2026-12-14T14:00:00+00:00','tracked')")
        tasks=Obj(get_linked_account_tenures=Mock(return_value=[
            {"player_id":1,"expected_rank":"paladin","effective_joined_at":datetime(2025,12,14,15,tzinfo=timezone.utc)},
            {"player_id":2,"expected_rank":"squire","effective_joined_at":datetime(2026,12,10,15,tzinfo=timezone.utc)}]))
        rank_rows=build_rank_evidence(result,guild,group,tasks,db.cursor())
        profile={"id":1,"username":"Member","latestSnapshot":{"createdAt":"2026-12-14T14:00:00Z",
            "data":{"bosses":{"chambers_of_xeric_challenge_mode":{"kills":50},
            "theatre_of_blood_hard_mode":{"kills":30},"tombs_of_amascut_expert":{"kills":40}}}}}
        rank_rows[0]["raid_kc"]=prestige_kc_evidence(profile,1,"Member",now)
        result["rank_evidence"]=rank_rows
        self.assertEqual(result,expected)

    async def test_real_http_routes_are_scope_and_token_bound(self):
        full=fixture()
        membership={k:v for k,v in full.items() if k!="rank_evidence"}
        apex=ApexEvidenceHTTPSCog(Obj(),"a"*64,8095,contributions_enabled=True)
        apex.request_window=[]
        apex.contributions_membership=AsyncMock(return_value=web.json_response(full))
        bare=MembershipHTTPSCog(Obj(),"b"*64,8094,contributions_enabled=True)
        bare.bot=Obj(is_ready=lambda:False)
        app=web.Application()
        app.router.add_get("/contributions/rank-evidence",apex.rank_evidence,allow_head=False)
        app.router.add_get("/contributions/membership",bare.contributions_membership,allow_head=False)
        with patch.dict("os.environ",{"CP_RANK_EVIDENCE_ENABLED":"true"}):
            async with TestClient(TestServer(app)) as client:
                r=await client.get("/contributions/rank-evidence",headers={"Authorization":"Bearer "+"b"*64})
                self.assertEqual(r.status,404)
                r=await client.get("/contributions/rank-evidence?extra=1",headers={"Authorization":"Bearer "+"a"*64})
                self.assertEqual(r.status,404)
                r=await client.get("/contributions/rank-evidence",headers={"Authorization":"Bearer "+"a"*64})
                self.assertEqual(r.status,200)
                self.assertEqual(await r.json(),full)
                r=await client.get("/contributions/membership",headers={"Authorization":"Bearer "+"a"*64})
                self.assertEqual(r.status,404)
                r=await client.get("/contributions/membership?extra=1",headers={"Authorization":"Bearer "+"b"*64})
                self.assertEqual(r.status,404)
                r=await client.get("/contributions/membership",headers={"Authorization":"Bearer "+"b"*64})
                self.assertEqual(r.status,503) # no live identity cache, not a permissive fallback
        self.assertNotIn("rank_evidence",membership)
