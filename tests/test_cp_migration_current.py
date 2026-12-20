import sys
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,patch
from cp_migration_audit import current_rank_snapshot

class CurrentCohortTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_members_only_and_unresolved(self):
        stamp=int(time.time())
        guild=NS(chunked=True)
        tasks=object()
        bot=NS(is_ready=lambda:True,get_guild=lambda _:guild,get_cog=lambda _:tasks)
        group={"memberships":[{"player":{"id":11,"username":"One"}},{"player":{"id":12,"username":"Trial"}}]}
        load=AsyncMock(return_value=(group,[(1,"One",11),(2,"Trial",12)],[],stamp))
        rows=[{"discord_id":1,"membership":"member","rank":"squire","completed_months":0,"effective_tenure_date":"2026-12-20"},
              {"discord_id":2,"membership":"trial","rank":None,"completed_months":None,"effective_tenure_date":None}]
        cohort=NS(build_rows=lambda *args:(rows,{"member":1,"trial":0}),eligibility=lambda _: {1:("member","squire"),2:("trial",None),3:("member",None)})
        with patch.dict(sys.modules,{"cp_cohort_pilot":cohort,"novus_roles":NS(GUILD_ID=1)}):
            doc=await current_rank_snapshot((bot,"fixture",load))
            self.assertEqual(doc["members"][0]["wom_id"],11)
            self.assertEqual(doc["unlinked_members"],[{"discord_id":3,"rank":None}])
            self.assertEqual(doc["trials_excluded"],1)
            self.assertEqual(len(doc["members"]),1)
            cohort.eligibility=lambda _: {1:("member","squire"),2:("trial",None)}
            with self.assertRaises(ValueError):
                await current_rank_snapshot((bot,"fixture",load))
