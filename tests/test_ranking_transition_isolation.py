"""Ranking launch must preserve the approved trial transition boundary."""
import datetime as dt
import os
import sqlite3
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace as S
from unittest.mock import AsyncMock, Mock, patch

from cogs import verify_cog as verify
from cogs import tasks_cog as tasks
from novus_roles import ROLE_IDS

UTC=dt.timezone.utc


@dataclass(frozen=True)
class Role:
    id: int


class RankingApprovalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        env=patch.dict(os.environ,{"CP_MEMBERSHIP_APPROVAL_ENABLED":"true"})
        env.start()
        self.addCleanup(env.stop)
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        db_path=Path(directory.name)/"approval.db"
        connect=sqlite3.connect
        with connect(db_path) as db:
            db.execute("CREATE TABLE trial_analytics_episodes (guild_id INTEGER,discord_id INTEGER,episode_id INTEGER,ended_at TEXT)")
            db.execute("INSERT INTO trial_analytics_episodes VALUES (?,?,?,NULL)",(tasks.NOVUS_GUILD_ID,101,500))
        db_patch=patch.object(verify.sqlite3,"connect",side_effect=lambda *a,**kw:connect(db_path))
        db_patch.start()
        self.addCleanup(db_patch.stop)
        self.roles={v:Role(v) for v in ROLE_IDS.values()}
        self.roles[verify.CLAN_FRIEND_ROLE_ID]=Role(verify.CLAN_FRIEND_ROLE_ID)
        self.extra=Role(9999)
        self.actor=S(id=100,bot=False,roles=[self.roles[ROLE_IDS["council"]]])
        self.member=S(id=101,bot=False,roles=[self.roles[ROLE_IDS[k]] for k in ("verified","trial member","squire")]+[self.extra])
        self.member.add_roles=AsyncMock()
        self.member.remove_roles=AsyncMock()
        async def edit(*,roles,reason):
            self.member.roles=list(roles)
        self.member.edit=AsyncMock(side_effect=edit)
        self.live_actor=self.actor
        self.fetched_member=self.member
        self.member_reads=0
        self.member_on_refresh=None
        async def fetch(member_id):
            if member_id==self.actor.id:
                return self.live_actor
            if member_id==self.member.id:
                self.member_reads+=1
                if self.member_reads>=2 and self.member_on_refresh is not None:
                    return self.member_on_refresh
                return self.fetched_member
            raise AssertionError("Unexpected member fetch")
        self.guild=S(id=tasks.NOVUS_GUILD_ID,get_role=self.roles.get,fetch_member=AsyncMock(side_effect=fetch))
        self.cog=verify.VerifyCog(None)
        self.cog.log_approval=AsyncMock(return_value=True)
        self.authorize=Mock()
        now=int(dt.datetime.now(UTC).timestamp())
        self.projection={"guild_id":self.guild.id,"discord_id":101,"episode_id":500,
            "observed_at":now,"membership_observed_at":now,"deadline":now+3600,
            "trial_points":300,"lifetime_points":500,"required_trial_points":300}
        self.provider=AsyncMock(return_value=self.projection)
        self.projection_patch=patch("trial_cp_projection_client.projection_provider",return_value=self.provider)
        self.projection_patch.start()
        self.addCleanup(self.projection_patch.stop)

    async def approve(self,**kwargs):
        options={"pathway":"Raid Prep Program completed","pathway_verified":True,
                 "authorize_transition":self.authorize}
        options.update(kwargs)
        return await self.cog.approve_member(self.guild,self.actor,self.member,**options)

    def no_changes(self):
        self.authorize.assert_not_called()
        self.member.edit.assert_not_awaited()
        self.member.add_roles.assert_not_awaited()
        self.member.remove_roles.assert_not_awaited()

    async def test_exact_gate_then_atomic_duellist_graduation(self):
        self.projection["trial_points"]=299
        with self.assertRaisesRegex(ValueError,"300 eligible CP"):
            await self.approve()
        self.no_changes()
        self.member_reads=0
        self.projection["trial_points"]=300
        member,already,logged=await self.approve()
        self.assertFalse(already)
        self.assertTrue(logged)
        role_ids={r.id for r in member.roles}
        self.assertEqual(role_ids,{ROLE_IDS["member"],ROLE_IDS["duellist"],ROLE_IDS["verified"],self.extra.id})
        self.member.edit.assert_awaited_once()
        self.member.add_roles.assert_not_awaited()
        self.member.remove_roles.assert_not_awaited()
        self.authorize.assert_called_once()
        episode,required,forbidden,already=self.authorize.call_args.args
        self.assertEqual(episode,500)
        self.assertIn(ROLE_IDS["duellist"],required)
        self.assertIn(ROLE_IDS["squire"],forbidden)

    async def test_revoked_reviewer_blocks_transition(self):
        self.live_actor=S(id=100,bot=False,roles=[])
        with self.assertRaisesRegex(ValueError,"Staff approval authorization changed"):
            await self.approve()
        self.no_changes()

    async def test_member_role_change_during_projection_blocks_transition(self):
        self.member_on_refresh=S(id=101,bot=False,roles=list(self.member.roles)+[Role(9998)])
        with self.assertRaisesRegex(ValueError,"Applicant roles changed"):
            await self.approve()
        self.no_changes()

    async def test_wrong_or_stale_projection_and_missing_pathway_cannot_approve(self):
        with self.assertRaisesRegex(ValueError,"pathway completion"):
            await self.approve(pathway_verified=False)
        self.no_changes()
        self.member_reads=0
        self.projection["episode_id"]=499
        with self.assertRaisesRegex(ValueError,"episode or CP verification changed"):
            await self.approve()
        self.no_changes()

    async def test_direct_entry_does_not_claim_trial_or_require_trial_points(self):
        self.member.roles=[self.roles[ROLE_IDS["verified"]],self.extra]
        with self.assertRaisesRegex(ValueError,"Trial membership changed"):
            await self.approve()
        self.no_changes()
        self.member_reads=0
        member,already,logged=await self.approve(pathway="200+ raid KC",pathway_verified=False)
        self.assertEqual({r.id for r in member.roles},{ROLE_IDS["member"],ROLE_IDS["duellist"],ROLE_IDS["verified"],self.extra.id})
        self.provider.assert_not_awaited()
        self.assertIsNone(self.authorize.call_args.args[0])


class LegacyRankingIsolationTests(unittest.TestCase):
    def test_ranking_mode_is_scoped_and_explicit(self):
        self.assertFalse(tasks.ranking_membership_mode(tasks.NOVUS_GUILD_ID,{}))
        self.assertFalse(tasks.ranking_membership_mode(tasks.NOVUS_GUILD_ID,{"CP_MEMBERSHIP_APPROVAL_ENABLED":"TRUE"}))
        self.assertFalse(tasks.ranking_membership_mode(123,{"CP_MEMBERSHIP_APPROVAL_ENABLED":"true"}))
        self.assertTrue(tasks.ranking_membership_mode(tasks.NOVUS_GUILD_ID,{"CP_MEMBERSHIP_APPROVAL_ENABLED":"true"}))

    def test_legacy_promotion_recommendations_stop_but_join_diagnostics_remain(self):
        start=dt.datetime.now(UTC)-dt.timedelta(days=500)
        account={"player_id":88,"rsn":"test","wom_role":"squire","joined_at":start,
                 "effective_joined_at":start,"expected_rank":"paladin"}
        missing=dict(account,player_id=89,rsn="missing",joined_at=None)
        member=S(id=100,roles=[])
        guild=S(id=tasks.NOVUS_GUILD_ID,get_member=lambda did:member)
        cursor=Mock()
        cursor.fetchall.return_value=[(100,)]
        service=S(get_linked_account_tenures=Mock(return_value=[account,missing]))
        # Different group ID deliberately avoids consulting the independent CA adapter.
        with patch.object(tasks,"has_non_clan_role",return_value=False),patch.object(tasks,"has_novus_member_role",return_value=True):
            with patch.dict(os.environ,{"CP_MEMBERSHIP_APPROVAL_ENABLED":"false"}):
                old=tasks.TasksCog.get_promotion_audit_entries(service,cursor,guild,{"id":1})
            with patch.dict(os.environ,{"CP_MEMBERSHIP_APPROVAL_ENABLED":"true"}):
                held=tasks.TasksCog.get_promotion_audit_entries(service,cursor,guild,{"id":1})
        self.assertEqual(len(old["overdue"]),1)
        self.assertEqual(held["overdue"],[])
        self.assertEqual(held["due_today"],[])
        self.assertEqual(held["upcoming"],[])
        self.assertEqual(held["active_accounts"],2)
        self.assertEqual(len(held["missing_join_dates"]),1)
