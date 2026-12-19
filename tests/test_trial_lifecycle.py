import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import trial_lifecycle as store

UTC=dt.timezone.utc

class TrialLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.patch=patch.object(store,"DB",str(Path(self.temp.name)/"test.db"))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        store.init()
        self.deadline=dt.datetime(2026,12,1,12,tzinfo=UTC)
        self.row=store.ensure_event(1,123,"raidtrial",self.deadline)

    def test_extension_keeps_original_episode_and_is_not_repeatable(self):
        now=self.deadline+dt.timedelta(hours=2)
        new=store.extend(self.row,self.deadline,now,3,456)
        self.assertEqual(new,now+dt.timedelta(days=3))
        self.assertEqual(store.effective_deadline(1,self.deadline),new)
        self.assertEqual(store.effective_deadline(2,self.deadline),self.deadline)
        self.assertEqual(store.effective_deadline(1,self.deadline+dt.timedelta(days=1)),self.deadline+dt.timedelta(days=1))
        self.assertEqual(store.event(1,self.deadline)["decision"],"extended")
        self.assertEqual(store.event(1,self.deadline)["actor"],456)
        with self.assertRaises(ValueError):
            store.extend(self.row,self.deadline,now,7,789)
        self.assertEqual(store.ensure_event(1,123,"raidtrial",new)["decision"],None)

    def test_stale_and_early_extension_cannot_replace_current_deadline(self):
        with self.assertRaisesRegex(ValueError,"not expired"):
            store.extend(self.row,self.deadline,self.deadline-dt.timedelta(seconds=1),3,456)
        # A stale review with a wrong base must not create an override.
        with self.assertRaisesRegex(ValueError,"deadline changed"):
            store.extend(self.row,self.deadline-dt.timedelta(days=1),self.deadline,3,456)
        self.assertIsNone(store.event(1,self.deadline)["decision"])
        new=store.extend(self.row,self.deadline,self.deadline,3,456)
        current=store.ensure_event(1,123,"raidtrial",new)
        next_deadline=store.extend(current,self.deadline,new,7,789)
        self.assertEqual(store.effective_deadline(1,self.deadline),next_deadline)
        self.assertEqual(next_deadline,new+dt.timedelta(days=7))
        with self.assertRaises(ValueError):
            store.extend(self.row,self.deadline,next_deadline,3,456)
        self.assertEqual(store.effective_deadline(1,self.deadline),next_deadline)

    def test_deliveries_survive_reinitialization(self):
        store.patch(self.row,reminder="sent",expired_dm="blocked",staff_message=42)
        store.init()
        saved=store.by_message(42)
        self.assertEqual(saved["reminder"],"sent")
        self.assertEqual(saved["expired_dm"],"blocked")
        self.assertEqual(store.ensure_event(1,123,"raidtrial",self.deadline)["staff_message"],42)

    def test_dirty_generation_prevents_lost_updates(self):
        store.mark_dirty()
        first=store.pending_refresh()
        store.mark_dirty()
        store.clear_refresh(first)
        self.assertIsNotNone(store.pending_refresh())
        store.clear_refresh(store.pending_refresh())
        self.assertIsNone(store.pending_refresh())

    def test_extension_options(self):
        with self.assertRaises(ValueError):
            store.extension_deadline(self.deadline,self.deadline,1)
        self.assertEqual(store.extension_deadline(self.deadline,self.deadline,7),self.deadline+dt.timedelta(days=7))

if __name__=="__main__":
    unittest.main()


class ConclusionPresentationTests(TrialLifecycleTests):
    def test_final_response_and_notice_text(self):
        from cogs.trial_lifecycle_cog import conclusion_response, conclusion_summary
        req={"response":None,"state":"sent"}
        self.assertEqual(conclusion_response(req),"No response received before conclusion.")
        self.assertIn("requirements not met",conclusion_summary({"member_id":123,"eligible":0},req))
        self.assertIn("no response",conclusion_summary({"member_id":123,"eligible":0},req))
        self.assertNotIn("requirements not met",conclusion_summary({"member_id":123,"eligible":None},req))
        self.assertNotIn("no response",conclusion_summary({"member_id":123,"eligible":0},{"response":None,"state":"blocked"}))
        self.assertEqual(conclusion_response({"response":"Request Extension","state":"sent"}),"Request Extension • Review closed.")

    def test_scoped_conclusion_and_durable_notice(self):
        store.patch(self.row,decision="concluded",actor=456,staff_message=42)
        self.assertIsNone(store.concluded_review(123,456,self.deadline,self.deadline+dt.timedelta(minutes=1)))
        row=store.ensure_event(2,123,"kc",self.deadline)
        store.patch(row,decision="concluded",actor=456,staff_message=43)
        self.assertEqual(store.concluded_review(123,456,self.deadline,self.deadline+dt.timedelta(minutes=1))["staff_message"],43)
        self.assertIsNone(store.concluded_review(123,789,self.deadline,self.deadline+dt.timedelta(minutes=1)))
        store.record_conclusion_notice(43,99)
        store.record_conclusion_notice(43,100)
        self.assertEqual(store.conclusion_notice(43),99)


    def test_conclusion_reason_persists_and_fallback_uses_recorded_facts(self):
        from cogs.trial_lifecycle_cog import conclusion_reason
        store.patch(self.row,eligible=0,conclusion_reason="Trial requirements not completed.")
        store.init()
        saved=store.event(1,self.deadline)
        self.assertEqual(conclusion_reason(saved,None),"Trial requirements not completed.")
        store.patch(saved,conclusion_reason=None)
        saved=store.event(1,self.deadline)
        self.assertIn("requirements",conclusion_reason(saved,{"state":"sent","response":None}))
        self.assertIn("No response",conclusion_reason(saved,{"state":"sent","response":None}))
        self.assertNotIn("No response",conclusion_reason(saved,{"state":"blocked","response":None}))
        store.patch(saved,eligible=None)
        self.assertIn("clarification",conclusion_reason(store.event(1,self.deadline),None))


class DeadlineCPReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_review_updates_existing_status_without_lifetime(self):
        from types import SimpleNamespace as Obj
        from unittest.mock import AsyncMock
        import discord
        from cogs.trial_lifecycle_cog import TrialLifecycleCog
        from novus_roles import GUILD_ID,ROLE_IDS
        from trial_cp_notice import notice_content_key
        now=dt.datetime(2026,12,18,20,tzinfo=UTC)
        deadline=now-dt.timedelta(seconds=1)
        member=Obj(id=20,bot=False,roles=[Obj(id=ROLE_IDS[x]) for x in ("verified","trial member")])
        guild=Obj(id=GUILD_ID)
        projection=dict(guild_id=GUILD_ID,discord_id=20,episode_id=7,observed_at=int(now.timestamp()),
            membership_observed_at=int(now.timestamp()),deadline=int(deadline.timestamp()),
            trial_points=299,lifetime_points=700,required_trial_points=300)
        bot=Obj(trial_cp_notice_provider=AsyncMock(return_value=projection))
        cog=Obj(bot=bot)
        row={"decision":None,"deadline":store.stamp(deadline),"episode_id":7,"eligible":1}
        card=discord.Embed(title="Trial")
        card.add_field(name="Status",value="Awaiting review",inline=False)
        with patch("trial_cp_notice.notice_enabled",return_value=True),patch("trial_cp_notice.time.time",return_value=int(now.timestamp())),patch("cogs.trial_lifecycle_cog.utcnow",return_value=now):
            await TrialLifecycleCog.add_deadline_cp_review(cog,card,guild,member,row)
            first=notice_content_key(card)
            await TrialLifecycleCog.add_deadline_cp_review(cog,card,guild,member,row)
        self.assertEqual(notice_content_key(card),first)
        self.assertIn("staff-approved extension",card.fields[0].value)
        self.assertIn("299/300",card.fields[1].value)
        self.assertNotIn("Lifetime",card.fields[1].value)
        self.assertEqual(len(card.fields),2)
        bot.trial_cp_notice_provider.assert_awaited_with(20,7,review_deadline=int(deadline.timestamp()))


class TrialDecisionAuthorizationTests(unittest.IsolatedAsyncioTestCase):
    async def test_revoked_staff_cannot_extend_and_fresh_staff_can(self):
        import asyncio
        from types import SimpleNamespace as Obj
        from unittest.mock import AsyncMock,Mock
        from cogs.trial_lifecycle_cog import TrialLifecycleCog
        from novus_roles import GUILD_ID,MOD_CHAT_ID,ROLE_IDS,STAFF_IDS
        now=dt.datetime(2026,12,19,20,tzinfo=UTC)
        start=now-dt.timedelta(days=15)
        from trial_policy import trial_deadline
        deadline=trial_deadline(start,"raidtrial")
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.object(store,"DB",str(Path(tmp.name)/"trial.sqlite")):
            store.init()
            row=store.ensure_event(7,20,"raidtrial",deadline)
            store.patch(row,staff_message=42)
            member=Obj(id=20,bot=False,roles=[Obj(id=ROLE_IDS[x]) for x in ("verified","trial member")],
                       remove_roles=AsyncMock())
            staff_actor=Obj(id=99,bot=False,roles=[Obj(id=next(iter(STAFF_IDS)))])
            revoked=Obj(id=99,bot=False,roles=[])
            live_actor=revoked
            async def fetch_member(did):
                return member if did==20 else live_actor
            guild=Obj(id=GUILD_ID,fetch_member=AsyncMock(side_effect=fetch_member))
            interaction=Obj(guild_id=GUILD_ID,channel_id=MOD_CHAT_ID,guild=guild,
                            user=staff_actor,response=Obj(defer=AsyncMock()))
            tc=Obj(trial_timing=AsyncMock(return_value=("raidtrial",start,deadline)))
            verify=Obj(lock=Mock(side_effect=lambda *_:asyncio.Lock()))
            analytics=Obj(lock=Mock(side_effect=lambda *_:asyncio.Lock()))
            cogs={"TrialKCEligibilityCog":tc,"VerifyCog":verify,"TrialAnalyticsCog":analytics}
            cog=Obj(bot=Obj(get_cog=cogs.get),lock=asyncio.Lock(),
                    finish_decision=AsyncMock(),refresh_report=AsyncMock())
            with patch("cogs.trial_lifecycle_cog.episode",return_value={"episode_id":7}),patch(
                    "cogs.trial_lifecycle_cog.utcnow",return_value=now),patch(
                    "cogs.trial_lifecycle_cog.notice",new_callable=AsyncMock) as notice:
                await TrialLifecycleCog.decide(cog,interaction,42,3)
                self.assertIsNone(store.event(7,deadline)["decision"])
                self.assertIn("Staff authorization changed",notice.await_args.args[2])
                cog.finish_decision.assert_not_awaited()
                live_actor=staff_actor
                await TrialLifecycleCog.decide(cog,interaction,42,3)
                record=store.event(7,deadline)
                self.assertEqual(record["decision"],"extended")
                self.assertEqual(record["actor"],99)
                self.assertEqual(store.effective_deadline(7,deadline),now+dt.timedelta(days=3))
                member.remove_roles.assert_not_awaited()
                cog.finish_decision.assert_awaited_once()
