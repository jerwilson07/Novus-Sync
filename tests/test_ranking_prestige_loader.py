import unittest
from datetime import datetime,timezone
from unittest.mock import AsyncMock,Mock
from ranking_prestige_loader import PrestigeEvidenceLoader

class PrestigeLoaderTests(unittest.IsolatedAsyncioTestCase):
    async def test_bounded_same_primary_lookup_and_cache(self):
        now=datetime.now(timezone.utc)
        roster=[{"wom_id":i,"rsn":f"Player{i}"} for i in range(1,7)]
        rows=[{"discord_id":i+100,"prestige_wom_id":i,"ca_tier":"master"} for i in range(1,7)]
        snapshot={"roster":roster,"rank_evidence":rows,"active_discord_ids":[i+100 for i in range(1,7)],
                  "links":[{"discord_id":i+100,"wom_id":i,"primary":True} for i in range(1,7)]}
        def get(url,**kwargs):
            i=int(url.rsplit("Player",1)[1])
            self.assertFalse(kwargs["allow_redirects"])
            response=Mock(status=200)
            response.json=AsyncMock(return_value={"id":i,"username":f"Player{i}","latestSnapshot":{
                "createdAt":now.isoformat(),"data":{"bosses":{"chambers_of_xeric_challenge_mode":{"kills":50}}}}})
            cm=Mock()
            cm.__aenter__=AsyncMock(return_value=response)
            cm.__aexit__=AsyncMock(return_value=False)
            return cm
        session=Mock()
        session.get=Mock(side_effect=get)
        loader=PrestigeEvidenceLoader(session)
        await loader.enrich(snapshot)
        self.assertEqual(session.get.call_count,4)
        self.assertEqual(sum("raid_kc" in r for r in rows),4)
        await loader.enrich(snapshot)
        self.assertEqual(session.get.call_count,6)
        self.assertTrue(all(r["raid_kc"]["cox_cm"]==50 and r["raid_kc"]["tfa"] is None for r in rows))
        await loader.enrich(snapshot)
        self.assertEqual(session.get.call_count,6)

    async def test_no_lookup_for_mismatched_or_nonqualifying_account(self):
        session=Mock()
        loader=PrestigeEvidenceLoader(session)
        snapshot={"roster":[{"wom_id":1,"rsn":"Main"},{"wom_id":2,"rsn":"Alt"}],
                  "links":[{"wom_id":1,"discord_id":10,"primary":True}],
                  "active_discord_ids":[10],"rank_evidence":[
                    {"discord_id":10,"prestige_wom_id":2,"ca_tier":"master"},
                    {"discord_id":10,"prestige_wom_id":1,"ca_tier":"elite"}]}
        await loader.enrich(snapshot)
        session.get.assert_not_called()
