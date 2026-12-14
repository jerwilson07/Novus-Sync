import unittest
from datetime import datetime,timezone
from types import SimpleNamespace as Obj
from unittest.mock import Mock
from novus_roles import ROLE_IDS,GUILD_ID
from ranking_rank_evidence import build_rank_evidence,completed_months

class RankEvidenceTests(unittest.TestCase):
    def test_calendar_month_clamp(self):
        start=datetime(2026,1,31,12,tzinfo=timezone.utc)
        self.assertEqual(completed_months(start,datetime(2026,2,28,20,tzinfo=timezone.utc)),1)
        self.assertEqual(completed_months(start,datetime(2026,2,27,20,tzinfo=timezone.utc)),0)

    def test_linked_tenure_not_added_and_trial_not_inferred(self):
        now=datetime(2026,12,14,15,tzinfo=timezone.utc)
        def member(*names):
            return Obj(bot=False,roles=[Obj(id=ROLE_IDS[name]) for name in names])
        members={10:member("member","paladin","master"),20:member("trial member")}
        guild=Obj(id=GUILD_ID,get_member=members.get)
        snapshot={"guild_id":GUILD_ID,"group_id":25802,"generated_at":int(now.timestamp()),
                  "active_discord_ids":[10],"trial_discord_ids":[20],
                  "links":[{"discord_id":10,"wom_id":1},{"discord_id":10,"wom_id":2},
                           {"discord_id":20,"wom_id":3}]}
        def account(wid,year,month):
            return {"player_id":wid,"expected_rank":"paladin",
                    "effective_joined_at":datetime(year,month,14,12,tzinfo=timezone.utc)}
        tasks=Obj(get_linked_account_tenures=Mock(return_value=[account(1,2025,12),account(2,2025,6),account(99,2020,1)]))
        rows=build_rank_evidence(snapshot,guild,{"memberships":[]},tasks,Obj())
        self.assertEqual(rows,[{"discord_id":10,"current_rank":"paladin","completed_months":18,"held_skill_ranks":["master"]},
                               {"discord_id":20,"current_rank":None,"completed_months":None,"held_skill_ranks":[]}])
        tasks.get_linked_account_tenures.assert_called_once()
        members[10]=member("member","paladin","knight")
        self.assertIsNone(build_rank_evidence(snapshot,guild,{"memberships":[]},tasks,Obj())[0]["current_rank"])
        members[10]=member("clan friend","member")
        with self.assertRaises(ValueError):
            build_rank_evidence(snapshot,guild,{"memberships":[]},tasks,Obj())
