import unittest
from unittest.mock import patch,AsyncMock
from types import SimpleNamespace as Obj
from tempfile import TemporaryDirectory
from pathlib import Path
import time
from aiohttp import web
from aiohttp.test_utils import TestClient,TestServer
from cp_cohort_pilot import attach_cohort,PATH,COUNCIL_PATH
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
