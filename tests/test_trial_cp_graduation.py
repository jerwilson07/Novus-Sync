import unittest
from datetime import datetime, timezone
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock, patch
from novus_roles import GUILD_ID, ROLE_IDS
from trial_cp_graduation import (
    POLICY_VERSION, gate_requested, policy_ready, require_trial_graduation, entry_rank_plan,
)

def role(name):
    return Obj(id=ROLE_IDS[name])

class GraduationGuardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.env = dict(CP_TRIAL_GRADUATION_ENABLED="true",
                        CP_TRIAL_GRADUATION_APPROVED_POLICY=POLICY_VERSION,
                        CP_TRIAL_NOTICE_ENABLED="true",
                        CP_TRIAL_PROJECTION_CLIENT_ENABLED="true")
        self.guild = Obj(id=GUILD_ID)
        self.member = Obj(id=20, bot=False, roles=[role("verified"), role("trial member")])
        self.actor = Obj(id=99, roles=[role("moderator")])
        self.evidence = dict(episode_id=7, graduation=True, pathway="raidtrial",
                             approval_pathway="raidtrial", deadline=datetime.fromtimestamp(2000,timezone.utc))
        self.data = dict(guild_id=GUILD_ID, discord_id=20, episode_id=7, observed_at=1000,
                         membership_observed_at=990, deadline=2000, trial_points=300,
                         lifetime_points=600, required_trial_points=300)
        self.app = Obj(graduation_evidence=AsyncMock(return_value=self.evidence))
        self.provider = AsyncMock(return_value=self.data)
        self.bot = Obj(get_cog=Mock(return_value=self.app), trial_cp_notice_provider=self.provider)

    async def gate(self, env=None, episode=7):
        with patch("trial_cp_graduation.time.time",return_value=1000):
            return await require_trial_graduation(self.bot,self.guild,self.actor,self.member,episode,
                                                  environ=self.env if env is None else env)

    async def test_disabled_and_incomplete_activation(self):
        self.assertFalse(gate_requested({}))
        self.assertIsNone(await self.gate({}))
        self.assertTrue(policy_ready(self.env))
        for key in self.env:
            with self.subTest(key=key):
                flags = dict(self.env)
                del flags[key]
                with self.assertRaises(ValueError):
                    await self.gate(flags)
        self.provider.assert_not_awaited()

    async def test_all_pathways_and_exact_boundary(self):
        for assigned,completed in (("raidtrial","raidtrial"),("kc","standard"),("kc","alternative"),("rpp","rpp")):
            with self.subTest(assigned=assigned,completed=completed):
                self.app.graduation_evidence.return_value=dict(self.evidence,pathway=assigned,approval_pathway=completed)
                self.assertEqual(await self.gate(),self.data)
        self.app.graduation_evidence.assert_awaited_with(self.guild,self.member,fresh=True)
        self.provider.assert_awaited_with(20,7)
        self.provider.return_value=dict(self.data,trial_points=299,lifetime_points=20000)
        with self.assertRaisesRegex(ValueError,"1 more eligible CP"):
            await self.gate()

    async def test_stale_wrong_episode_deadline_and_unavailable(self):
        for change in (dict(episode_id=8),dict(observed_at=800),dict(discord_id=21),
                       dict(deadline=2001),dict(deadline=999),dict(trial_points=601)):
            self.provider.return_value=dict(self.data,**change)
            with self.subTest(change=change),self.assertRaises(ValueError):
                await self.gate()
        self.provider.side_effect=TimeoutError()
        with self.assertRaises(ValueError):
            await self.gate()

    async def test_pathway_mismatch_staff_identity_and_role_requirements(self):
        for change in (dict(episode_id=8),dict(graduation=False),dict(approval_pathway="rpp"),dict(deadline=None)):
            self.app.graduation_evidence.return_value=dict(self.evidence,**change)
            with self.subTest(change=change),self.assertRaises(ValueError):
                await self.gate()
        self.app.graduation_evidence.return_value=self.evidence
        self.actor.id=self.member.id
        with self.assertRaises(ValueError):
            await self.gate()
        self.actor.id=99
        self.member.roles.append(role("member"))
        with self.assertRaises(ValueError):
            await self.gate()
        self.provider.assert_not_awaited()

    def test_rank_plan_preserves_higher_rank_and_unrelated_roles(self):
        squire,duellist,knight=(ROLE_IDS[x] for x in ("squire","duellist","knight"))
        self.assertEqual(entry_rank_plan([]),((duellist,),()))
        self.assertEqual(entry_rank_plan([squire,123]),((duellist,),(squire,)))
        self.assertEqual(entry_rank_plan([knight,123]),((),()))
        self.assertEqual(entry_rank_plan([duellist,squire,123]),((),(squire,)))

class SharedApprovalTests(unittest.IsolatedAsyncioTestCase):
    async def test_insufficient_cp_blocks_role_writes_in_shared_approval(self):
        from cogs.verify_cog import VerifyCog
        from trial_cp_graduation import POLICY_VERSION
        from contextlib import contextmanager
        roles={name:role(name) for name in ("member","squire","duellist","trial member","verified","clan friend","moderator")}
        class Member:
            id=20
            bot=False
            def __init__(self):
                self.roles=[roles["trial member"],roles["verified"]]
                self.add_roles=AsyncMock()
                self.remove_roles=AsyncMock()
        member=Member()
        actor=Obj(id=99,roles=[roles["moderator"]])
        guild=Obj(id=GUILD_ID,get_role=lambda rid:next((r for r in roles.values() if r.id==rid),None),
                  fetch_member=AsyncMock(return_value=member))
        app=Obj(graduation_evidence=AsyncMock(return_value=dict(
            episode_id=7,graduation=True,pathway="raidtrial",approval_pathway="raidtrial",
            deadline=datetime.fromtimestamp(2000,timezone.utc))))
        provider=AsyncMock(return_value=dict(guild_id=GUILD_ID,discord_id=20,episode_id=7,
            observed_at=1000,membership_observed_at=990,deadline=2000,trial_points=299,
            lifetime_points=900,required_trial_points=300))
        bot=Obj(get_cog=Mock(return_value=app),trial_cp_notice_provider=provider)
        cog=VerifyCog(bot)
        cog.log_approval=AsyncMock()
        db=Mock()
        db.execute.return_value.fetchall.return_value=[(7,)]
        @contextmanager
        def fake_connection(*args,**kwargs):
            yield db
        env=dict(CP_TRIAL_GRADUATION_ENABLED="true",
                 CP_TRIAL_GRADUATION_APPROVED_POLICY=POLICY_VERSION,
                 CP_TRIAL_NOTICE_ENABLED="true",CP_TRIAL_PROJECTION_CLIENT_ENABLED="true")
        with patch.dict("os.environ",env,clear=False),patch("cogs.verify_cog.sqlite3.connect",fake_connection),patch("trial_cp_graduation.time.time",return_value=1000):
            with self.assertRaisesRegex(ValueError,"1 more eligible CP"):
                await cog.approve_member(guild,actor,member)
        member.add_roles.assert_not_awaited()
        member.remove_roles.assert_not_awaited()
        cog.log_approval.assert_not_awaited()
        provider.assert_awaited_once_with(20,7)
