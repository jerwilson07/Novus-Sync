import asyncio
import time
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock,patch
from aiohttp import web
from cogs.ranking_registry_cog import ApexEvidenceHTTPSCog
from ranking_registry import GROUP_ID,build_contributions_snapshot
from novus_roles import GUILD_ID,ROLE_IDS

def member(*names):
    return Obj(bot=False,roles=[Obj(id=ROLE_IDS[n]) for n in names])

class TransportReadbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.members={11:member("verified","member"),12:member("verified","trial member")}
        self.guild=Obj(id=GUILD_ID,chunked=True,get_member=self.members.get)
        self.group={"id":GROUP_ID,"memberCount":2,"memberships":[
            {"player":{"id":1,"username":"Main"}},{"player":{"id":2,"username":"Trial"}}]}
        self.primary=[(11,"Main",1),(12,"Trial",2)]
        self.cog=ApexEvidenceHTTPSCog(Obj(is_ready=lambda:True,get_guild=lambda _:self.guild),
                                    "a"*64,8095,contributions_enabled=True)
        self.snapshot=build_contributions_snapshot(self.group,self.primary,[],self.guild,now=int(time.time()))
        self.request=Obj(headers={"Authorization":"Bearer "+"a"*64})

    async def test_cache_readback_detects_role_and_link_changes(self):
        self.assertTrue(self.cog._cached_membership_current(self.snapshot,self.guild,self.primary,[]))
        signature=self.cog._membership_role_signature(self.snapshot,self.guild)
        self.members[12]=member("verified","member")
        self.assertFalse(self.cog._cached_membership_current(self.snapshot,self.guild,self.primary,[]))
        self.assertNotEqual(signature,self.cog._membership_role_signature(self.snapshot,self.guild))
        self.members[12]=member("verified","trial member")
        self.assertFalse(self.cog._cached_membership_current(self.snapshot,self.guild,[(11,"Main",1)],[]))
        self.members[11]=member("member")
        with self.assertRaises(ValueError):
            self.cog._membership_role_signature(self.snapshot,self.guild)

    async def test_cached_readback_does_not_advance_timestamp(self):
        self.cog.contributions_cached=self.snapshot
        self.cog.contributions_role_signature=self.cog._membership_role_signature(self.snapshot,self.guild)
        with patch("cogs.ranking_registry_cog.read_links",return_value=(self.primary,[])):
            result=await self.cog.contributions_membership(self.request)
        import json
        self.assertEqual(json.loads(result.text)["generated_at"],self.snapshot["generated_at"])

    async def test_transport_timeout_returns_service_unavailable(self):
        async def timeout(coro,*,timeout):
            self.assertEqual(timeout,28)
            coro.close()
            raise asyncio.TimeoutError()
        with patch("cogs.ranking_registry_cog.asyncio.wait_for",side_effect=timeout):
            with self.assertRaises(web.HTTPServiceUnavailable):
                await self.cog.contributions_membership(self.request)

    async def test_cached_rank_readback_rejects_changed_trial_window(self):
        cached=dict(self.snapshot,rank_evidence=[])
        self.cog.contributions_cached=cached
        self.cog.contributions_role_signature=self.cog._membership_role_signature(cached,self.guild)
        # With no fresh TasksCog, a changed trial window must return 503,
        # not serve the old rank snapshot.
        with patch("cogs.ranking_registry_cog.read_links",return_value=(self.primary,[])), patch.object(self.cog,"_trial_windows_current",return_value=False):
            with self.assertRaises(web.HTTPServiceUnavailable):
                await self.cog.contributions_membership(self.request)
        self.assertIsNone(self.cog.contributions_cached)
