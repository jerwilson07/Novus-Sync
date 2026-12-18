import unittest
from unittest.mock import patch,AsyncMock
from types import SimpleNamespace as Obj
from tempfile import TemporaryDirectory
from pathlib import Path
import time
from aiohttp import web
from aiohttp.test_utils import TestClient,TestServer
from cp_cohort_pilot import attach_cohort,PATH,COUNCIL_PATH,COUNCIL_AUDIT_PATH,diagnose_evidence,primary_issue,build_rows
from dink_feed_registry import GROUP_ID
import sqlite3
from novus_roles import GUILD_ID, ROLE_IDS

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

    async def test_council_profile_scope_and_live_revocation(self):
        did=123456789012345678
        roles=lambda *names:[Obj(id=ROLE_IDS[name]) for name in names]
        member=Obj(id=did,bot=False,roles=roles("verified","member","paladin","council"))
        guild=Obj(id=GUILD_ID,chunked=True,members=[member],
                  get_member=lambda user:member if user==did else None)
        bot=Obj(is_ready=lambda:True,get_guild=lambda _:guild,get_cog=lambda _:object())
        primary=[(did,"vecs",101)]
        group={"memberships":[{"player":{"id":101,"username":"vecs"}}]}
        rows=[{"discord_id":did,"membership":"member","rank":"paladin",
               "completed_months":18,"effective_tenure_date":"2025-06-14"}]
        with TemporaryDirectory() as tmp:
            (Path(tmp)/"wom_multi.db").touch()
            env={"CP_COHORT_PILOT_ENABLED":"true","CP_COUNCIL_RANK_PILOT_ENABLED":"true",
                 "CP_COHORT_PILOT_TOKEN":"a"*64,"NOVUS_DATA_DIR":tmp}
            loader=AsyncMock(return_value=(group,primary,[],int(time.time())))
            with patch("cp_cohort_pilot.evidence_loader",return_value=loader), \
                 patch("cp_cohort_pilot.build_rows",return_value=(rows,{"member":0,"trial":0})), \
                 patch("cp_cohort_pilot.read_links",return_value=(primary,[])), \
                 patch("cp_cohort_pilot.vecs_achievement_document",new_callable=AsyncMock) as achievement:
                achievement.return_value={"fixture":True}
                app=web.Application()
                attach_cohort(bot,app,env)
                async with TestClient(TestServer(app)) as client:
                    headers={"Authorization":"Bearer "+"a"*64,"X-Novus-Probe-Nonce":"b"*32,
                             "X-Novus-Council-User":str(did)}
                    unknown=dict(headers,**{"X-Novus-Council-User":str(did+1)})
                    self.assertEqual((await client.get(COUNCIL_PATH,headers=unknown)).status,404)
                    member.roles=roles("verified","member","paladin")
                    self.assertEqual((await client.get(COUNCIL_PATH,headers=headers)).status,404)
                    loader.assert_not_awaited()
                    member.roles=roles("verified","member","paladin","council")
                    response=await client.get(COUNCIL_PATH,headers=headers)
                    self.assertEqual(response.status,200)
                    result=await response.json()
                    self.assertEqual(result["snapshot"]["active_discord_ids"],[did])
                    self.assertEqual(result["snapshot"]["roster"],[{"wom_id":101,"rsn":"vecs"}])
                    self.assertEqual(response.headers["Cache-Control"],"no-store")

                    async def revoke_council(*args):
                        member.roles=roles("verified","member","paladin")
                        return {"fixture":True}
                    achievement.side_effect=revoke_council
                    self.assertEqual((await client.get(COUNCIL_PATH,headers=headers)).status,404)

                    member.roles=roles("verified","member","paladin","council")
                    async def change_rank(*args):
                        member.roles=roles("verified","member","knight","council")
                        return {"fixture":True}
                    achievement.side_effect=change_rank
                    self.assertEqual((await client.get(COUNCIL_PATH,headers=headers)).status,404)

                    member.roles=roles("verified","member","paladin","council")
                    async def change_skill_rank(*args):
                        member.roles=roles("verified","member","paladin","council","master")
                        return {"fixture":True}
                    achievement.side_effect=change_skill_rank
                    self.assertEqual((await client.get(COUNCIL_PATH,headers=headers)).status,503)

    async def test_audit_only_fresh_council_and_never_uses_scoring_snapshot(self):
        did=123456789012345678
        with TemporaryDirectory() as tmp:
            (Path(tmp)/"wom_multi.db").touch()
            env={"CP_COHORT_PILOT_ENABLED":"true","CP_COUNCIL_RANK_PILOT_ENABLED":"true",
                 "CP_COHORT_PILOT_TOKEN":"a"*64,"NOVUS_DATA_DIR":tmp}
            stamp=int(time.time())
            loader=AsyncMock(return_value=({},[],[],stamp))
            council=Obj(id=did,bot=False,roles=[Obj(id=ROLE_IDS["council"])])
            outsider=Obj(id=did,bot=False,roles=[])
            guild=Obj(id=GUILD_ID,fetch_member=AsyncMock(return_value=outsider))
            bot=Obj(is_ready=lambda:True,get_guild=lambda _:guild,get_cog=lambda _:object())
            issue={"discord_id":did,"membership":"trial","issue":"trial_start_unverified"}
            with patch("cp_cohort_pilot.evidence_loader",return_value=loader), \
                 patch("cp_cohort_pilot.read_links",return_value=([],[])), \
                 patch("cp_cohort_pilot.diagnose_evidence",return_value=[issue]), \
                 patch("cp_cohort_pilot.build_rows",side_effect=ValueError("Normal snapshot ambiguous")) as scoring:
                app=web.Application()
                attach_cohort(bot,app,env)
                async with TestClient(TestServer(app)) as client:
                    self.assertEqual((await client.get(COUNCIL_AUDIT_PATH)).status,404)
                    headers={"Authorization":"Bearer "+"a"*64,"X-Novus-Probe-Nonce":"b"*32,"X-Novus-Council-User":str(did)}
                    self.assertEqual((await client.get(COUNCIL_AUDIT_PATH,headers=headers)).status,404)
                    loader.assert_not_awaited()
                    guild.fetch_member.side_effect=[council,outsider,council,council]
                    self.assertEqual((await client.get(COUNCIL_AUDIT_PATH,headers=headers)).status,404)
                    result=await client.get(COUNCIL_AUDIT_PATH,headers=headers)
                    self.assertEqual(result.status,200)
                    self.assertEqual(await result.json(),{"schema_version":1,"nonce":"b"*32,"generated_at":stamp,"issues":[issue]})
                    self.assertEqual(result.headers["Cache-Control"],"no-store")
                    scoring.assert_not_called()
                disabled=web.Application()
                attach_cohort(bot,disabled,dict(env,CP_COUNCIL_RANK_PILOT_ENABLED="false"))
                async with TestClient(TestServer(disabled)) as client:
                    self.assertEqual((await client.get(COUNCIL_AUDIT_PATH,headers=headers)).status,404)

    def test_read_only_diagnostics_show_ambiguous_links_and_trial_reason(self):
        roles=lambda *names:[Obj(id=ROLE_IDS[name]) for name in names]
        members=[Obj(id=i,bot=False,roles=roles("verified","member","paladin")) for i in (10,20,30)]
        members.append(Obj(id=40,bot=False,roles=roles("verified","trial member")))
        members.append(Obj(id=50,bot=False,roles=roles("verified","member")))
        guild=Obj(id=GUILD_ID,chunked=True,members=members)
        primary=[(10,"Name",1),(10,"Other",2),(20,"Name",3),(30,"Name",3),(40,"Trial",4),(50,"Out",99)]
        group={"id":GROUP_ID,"memberships":[{"player":{"id":i,"username":str(i)}} for i in (1,2,3,4)]}
        self.assertEqual(primary_issue(999,primary,{1,2,3,4},{}),"primary_missing")
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"wom_multi.db"
            with sqlite3.connect(path) as db:
                db.executescript("CREATE TABLE guild_configs(guild_id,group_id); CREATE TABLE links(guild_id,discord_id,rsn,wom_id); CREATE TABLE alt_links(guild_id,discord_id,rsn,wom_id);")
                db.execute("INSERT INTO guild_configs VALUES (?,?)",(GUILD_ID,GROUP_ID))
                db.executemany("INSERT INTO links VALUES (?,?,?,?)",[(GUILD_ID,*row) for row in primary])
            before=path.read_bytes()
            with patch("cp_cohort_pilot.has_verifiable_wom_roster",return_value=True),patch("cp_trial_window_evidence.inspect_trial_window",return_value=({},"trial_start_unverified")):
                issues=diagnose_evidence(guild,group,primary,[],int(time.time()),Obj(),path)
            self.assertEqual({(x["discord_id"],x["issue"]) for x in issues},
                {(10,"primary_ambiguous"),(20,"primary_link_conflict"),(30,"primary_link_conflict"),
                 (40,"trial_start_unverified"),(50,"rank_missing_or_ambiguous"),(50,"primary_outside_roster")})
            self.assertEqual(path.read_bytes(),before)

    def test_cohort_aggregate_holds_do_not_leak_member_identity_or_change_response(self):
        roles=lambda *names:[Obj(id=ROLE_IDS[name]) for name in names]
        missing=123456789012345678
        trial=234567890123456789
        guild=Obj(id=GUILD_ID,chunked=True,members=[
            Obj(id=missing,bot=False,roles=roles("verified","member","paladin")),
            Obj(id=trial,bot=False,roles=roles("verified","trial member"))])
        primary=[(missing,"PrivateMissing",99),(trial,"PrivateTrial",4)]
        group={"id":GROUP_ID,"memberships":[{"player":{"id":4,"username":"Trial"}}]}
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"wom_multi.db"
            with sqlite3.connect(path) as db:
                db.executescript("CREATE TABLE guild_configs(guild_id,group_id); CREATE TABLE links(guild_id,discord_id,rsn,wom_id); CREATE TABLE alt_links(guild_id,discord_id,rsn,wom_id);")
                db.execute("INSERT INTO guild_configs VALUES (?,?)",(GUILD_ID,GROUP_ID))
                db.executemany("INSERT INTO links VALUES (?,?,?,?)",[(GUILD_ID,*row) for row in primary])
            before=path.read_bytes()
            with patch("cp_cohort_pilot.build_feed_snapshot",return_value={"accounts":[{"wom_id":4}]}), \
                 patch("cp_trial_window_evidence.inspect_trial_window",return_value=({},"trial_start_unverified")), \
                 self.assertLogs("cp_cohort_pilot",level="INFO") as logs:
                rows,holds=build_rows(guild,group,primary,[],int(time.time()),Obj(),path)
            self.assertEqual(holds,{"member":1,"trial":0})
            self.assertEqual(rows,[{"discord_id":trial,"membership":"trial","rank":None,"completed_months":None,"effective_tenure_date":None}])
            combined=" ".join(logs.output)
            self.assertIn("'primary_outside_roster': 1",combined)
            self.assertIn("'trial_start_unverified': 1",combined)
            self.assertNotIn(str(missing),combined)
            self.assertNotIn(str(trial),combined)
            self.assertNotIn("Private",combined)
            self.assertEqual(path.read_bytes(),before)
