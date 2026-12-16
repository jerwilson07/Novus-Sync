import unittest
from types import SimpleNamespace as Obj
from unittest.mock import patch,AsyncMock
from aiohttp import web
from cogs.ranking_registry_cog import ApexEvidenceHTTPSCog,MembershipHTTPSCog

class ApexEvidenceScopeTests(unittest.IsolatedAsyncioTestCase):
    async def test_separate_scope_and_authenticated_rate_bound(self):
        cog=ApexEvidenceHTTPSCog(Obj(), "a"*64,8095,contributions_enabled=True)
        cog.request_window=[]
        cog.contributions_membership=AsyncMock(return_value="rank")
        good=Obj(headers={"Authorization":"Bearer "+"a"*64},query_string="")
        bad=Obj(headers={"Authorization":"Bearer "+"b"*64},query_string="")
        self.assertFalse(MembershipHTTPSCog.rank_evidence_allowed)
        with patch.dict("os.environ",{"CP_RANK_EVIDENCE_ENABLED":"true"}):
            with self.assertRaises(web.HTTPNotFound):
                await cog.rank_evidence(bad)
            for _ in range(12):
                self.assertEqual(await cog.rank_evidence(good),"rank")
            with self.assertRaises(web.HTTPTooManyRequests):
                await cog.rank_evidence(good)
        self.assertEqual(cog.contributions_membership.await_count,12)

    async def test_disabled_rank_and_query_rejected(self):
        cog=ApexEvidenceHTTPSCog(Obj(), "a"*64,8095,contributions_enabled=True)
        cog.request_window=[]
        cog.contributions_membership=AsyncMock()
        good=Obj(headers={"Authorization":"Bearer "+"a"*64},query_string="")
        with patch.dict("os.environ",{"CP_RANK_EVIDENCE_ENABLED":"false"}):
            with self.assertRaises(web.HTTPNotFound):
                await cog.rank_evidence(good)
        good.query_string="anything=1"
        with self.assertRaises(web.HTTPNotFound):
            await cog.rank_evidence(good)
        cog.contributions_membership.assert_not_awaited()
