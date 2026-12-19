"""Regression coverage for one paired weekly event and announcement."""
import datetime as dt
import discord
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from cogs import weekly_prize_claims as w
from event_mentions import EVENTS_ROLE_ID


class CombinedPublicationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.enterContext(patch.object(w,"DB",os.path.join(self.temp.name,"test.db")))
        self.enterContext(patch.dict(os.environ,{"WOM_WEEKLY_PUBLICATION_ENABLED":"true"}))
        self.enterContext(patch.object(w,"selection_confirmed",return_value=True))
        w.initialize()
        end=w.parse_time("2026-12-11T20:00:00Z")
        self.now=w.weekly_creation_at(end)
        self.rows=[{"kind":kind,"end_at":end.isoformat()} for kind in ("BOTW","ROTW")]
        self.selections=[{"metric":"nex"},{"metric":"the_fractured_archive"}]
        self.created={"BOTW":123,"ROTW":456}
        self.role=SimpleNamespace(id=EVENTS_ROLE_ID,mention=f"<@&{EVENTS_ROLE_ID}>",mentionable=False)
        self.events=[]
        self.posts=[]
        self.guild=SimpleNamespace(id=w.GUILD,icon=None,fetch_scheduled_events=AsyncMock(side_effect=lambda:list(self.events)))
        self.guild.me=object()
        self.guild.get_role=lambda rid:self.role if rid==EVENTS_ROLE_ID else None
        async def create(**kwargs):
            event=SimpleNamespace(id=111,creator_id=77,status=discord.EventStatus.scheduled,**kwargs)
            self.events.append(event)
            return event
        self.guild.create_scheduled_event=AsyncMock(side_effect=create)
        self.guild.fetch_scheduled_event=AsyncMock(side_effect=lambda mid:next(e for e in self.events if e.id==mid))
        async def history(**kwargs):
            for post in self.posts:
                yield post
        async def send(**kwargs):
            post=SimpleNamespace(id=222,author=SimpleNamespace(id=77),webhook_id=None,content=kwargs.get("content") or "",embeds=[kwargs["embed"]] if "embed" in kwargs else [])
            async def edit(**changes):
                post.content = changes.get("content", post.content)
                post.embeds = changes.get("embeds", [changes["embed"]] if "embed" in changes else post.embeds)
                return post
            post.edit = AsyncMock(side_effect=edit)
            self.posts.append(post)
            return post
        self.channel=SimpleNamespace(history=history,send=AsyncMock(side_effect=send),
            fetch_message=AsyncMock(side_effect=lambda mid:next(m for m in self.posts if m.id==mid)))
        self.channel.id=w.EVENTS_CHANNEL_ID
        self.channel.guild=self.guild
        self.channel.permissions_for=lambda member:SimpleNamespace(mention_everyone=True)
        self.cog=w.WeeklyPrizeClaims(SimpleNamespace(user=SimpleNamespace(id=77)))
        self.cog.events_channel=AsyncMock(return_value=self.channel)

    async def publish(self):
        await self.cog.publish_next_week(self.guild,self.rows,self.selections,self.created,self.now)

    async def test_pair_publishes_once_and_survives_restart(self):
        await self.publish()
        w.initialize()
        await self.publish()
        self.guild.create_scheduled_event.assert_awaited_once()
        self.channel.send.assert_awaited_once()
        kwargs=self.channel.send.await_args.kwargs
        self.assertTrue(kwargs['content'].startswith(self.role.mention+"\n"))
        self.assertIn("Mark **Interested**",kwargs['content'])
        self.assertIn(f"https://discord.com/events/{self.guild.id}/111",kwargs['content'])
        self.assertEqual(kwargs['allowed_mentions'].to_dict(),{'roles':[EVENTS_ROLE_ID],'parse':[]})
        self.assertEqual(self.events[0].name,"BOTW & ROTW")
        self.assertEqual(self.events[0].location,"W346")
        self.assertEqual(self.posts[0].embeds, [])
        self.assertTrue(self.events[0].description.endswith(w.WEEKLY_EVENT_END_LINE))
        self.assertIn("**[Nex]",self.events[0].description)
        self.assertIn(w.BASE+"123",self.events[0].description)
        self.assertIn(w.BASE+"456",self.events[0].description)
        with w.sqlite3.connect(w.DB) as conn:
            self.assertEqual(conn.execute("SELECT wom_id,stage,object_id FROM weekly_publication ORDER BY wom_id,stage").fetchall(),
                [(123,"event",111),(123,"post",222),(456,"event",111),(456,"post",222)])

    async def test_legacy_announcement_polished_without_reping_or_new_event(self):
        await self.publish()
        post = self.posts[0]
        event_url = f"https://discord.com/events/{self.guild.id}/111"
        post.content = f"{self.role.mention}\nMark **Interested** before Monday's launch: {event_url}"
        start,finish=w.next_competition_window(w.parse_time(self.rows[0]["end_at"]))
        post.embeds = [w.weekly_announcement_card(self.guild,111,start,finish,{"BOTW":"nex","ROTW":"the_fractured_archive"},(w.BASE+"123",w.BASE+"456"))]
        post.embeds[0].title = w.LEGACY_WEEKLY_ANNOUNCEMENT_TITLE
        post.embeds[0].description += f"\n[View Event]({event_url})"
        await self.publish()
        await self.publish()
        self.channel.send.assert_awaited_once()
        self.guild.create_scheduled_event.assert_awaited_once()
        post.edit.assert_awaited_once()
        self.assertEqual(post.edit.await_args.kwargs["allowed_mentions"].to_dict(), {"parse":[]})
        self.assertEqual(post.content, w.weekly_announcement_content(self.guild,111,self.role.mention))
        self.assertEqual(post.embeds, [])
        self.assertEqual(post.edit.await_args.kwargs["embeds"], [])

    async def test_old_native_event_description_migrates_in_place(self):
        await self.publish()
        event = self.events[0]
        event.description = ("**Boss of the Week:** [Nex](https://wiseoldman.net/competitions/123)\n\n"
                             "**Raid of the Week:** [The Fractured Archive](https://wiseoldman.net/competitions/456)")
        async def edit(**kwargs):
            event.description=kwargs["description"]
            return event
        event.edit=AsyncMock(side_effect=edit)
        await self.publish()
        await self.publish()
        event.edit.assert_awaited_once()
        self.assertEqual(set(event.edit.await_args.kwargs),{"description"})
        self.assertTrue(event.description.endswith(w.WEEKLY_EVENT_END_LINE))
        self.guild.create_scheduled_event.assert_awaited_once()
        self.channel.send.assert_awaited_once()

    async def test_native_post_conflict_not_edited_or_reposted(self):
        await self.publish()
        self.posts[0].content = "Unrelated message"
        with self.assertRaises(ValueError):
            await self.publish()
        self.posts[0].edit.assert_not_awaited()
        self.channel.send.assert_awaited_once()
        self.guild.create_scheduled_event.assert_awaited_once()

    async def test_no_publication_before_saturday_creation_time(self):
        self.now -= dt.timedelta(seconds=1)
        await self.publish()
        self.guild.create_scheduled_event.assert_not_awaited()
        self.channel.send.assert_not_awaited()
        self.now += dt.timedelta(seconds=1)
        await self.publish()
        self.guild.create_scheduled_event.assert_awaited_once()
        self.channel.send.assert_awaited_once()
        start,finish=w.next_competition_window(w.parse_time(self.rows[0]["end_at"]))
        self.assertEqual(self.events[0].start_time,start)
        self.assertEqual(self.events[0].end_time,finish)

    async def test_legacy_split_event_blocks_all_new_publication(self):
        start,finish=w.next_competition_window(w.parse_time(self.rows[0]["end_at"]))
        self.events.append(SimpleNamespace(id=12,name="Boss of the Week",start_time=start,end_time=finish,
            location=w.BASE+"123",description=""))
        with self.assertRaises(ValueError):
            await self.publish()
        self.guild.create_scheduled_event.assert_not_awaited()
        self.channel.send.assert_not_awaited()

    async def test_uncertain_event_creation_not_retried(self):
        self.guild.create_scheduled_event.side_effect=RuntimeError("uncertain")
        with self.assertRaises(RuntimeError):
            await self.publish()
        await self.publish()
        self.guild.create_scheduled_event.assert_awaited_once()
        self.channel.send.assert_not_awaited()

    async def test_late_restart_recovers_verified_pair_without_new_sends(self):
        await self.publish()
        start,_=w.next_competition_window(w.parse_time(self.rows[0]["end_at"]))
        self.now=start+dt.timedelta(minutes=15)
        with w.sqlite3.connect(w.DB) as conn:
            conn.execute("DELETE FROM weekly_publication")
        await self.publish()
        self.guild.create_scheduled_event.assert_awaited_once()
        self.channel.send.assert_awaited_once()
        with w.sqlite3.connect(w.DB) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM weekly_publication WHERE object_id IS NOT NULL").fetchone()[0],4)

    async def test_late_restart_never_creates_missing_event_or_announcement(self):
        start,_=w.next_competition_window(w.parse_time(self.rows[0]["end_at"]))
        self.now=start+dt.timedelta(minutes=15)
        await self.publish()
        self.guild.create_scheduled_event.assert_not_awaited()
        self.channel.send.assert_not_awaited()
        self.now=start-dt.timedelta(hours=1)
        self.channel.send.side_effect=RuntimeError("uncertain send")
        with self.assertRaises(RuntimeError):
            await self.publish()
        self.now=start+dt.timedelta(minutes=15)
        await self.publish()
        self.guild.create_scheduled_event.assert_awaited_once()
        self.channel.send.assert_awaited_once()

    async def test_foreign_event_with_matching_links_is_not_adopted(self):
        await self.publish()
        self.events[0].creator_id=999
        with self.assertRaises(ValueError):
            await self.publish()
        self.guild.create_scheduled_event.assert_awaited_once()
        self.channel.send.assert_awaited_once()

    async def test_legacy_active_event_location_migrated_without_republishing(self):
        await self.publish()
        e=self.events[0]
        e.location="Gielinor"
        e.status=discord.EventStatus.active
        active_now=e.start_time+dt.timedelta(days=2)
        original=(e.id,e.creator_id,e.name,e.description,e.start_time,e.end_time,e.status)
        async def edit(**kwargs):
            e.location=kwargs["location"]
            return e
        e.edit=AsyncMock(side_effect=edit)
        self.assertTrue(w.weekly_location_pending(e,active_now,77))
        with self.assertRaises(ValueError):
            await w.polish_weekly_event_location(e,{123,999},active_now,77)
        with self.assertRaises(ValueError):
            await w.polish_weekly_event_location(e,{123,456},active_now,999)
        e.edit.assert_not_awaited()
        await w.polish_weekly_event_location(e,{123,456},active_now,77)
        self.assertEqual(e.location,"W346")
        self.assertEqual((e.id,e.creator_id,e.name,e.description,e.start_time,e.end_time,e.status),original)
        self.assertFalse(w.weekly_location_pending(e,active_now,77))
        e.edit.assert_awaited_once_with(location="W346",reason="Standardize Novus weekly event world")
        self.guild.create_scheduled_event.assert_awaited_once()
        self.channel.send.assert_awaited_once()
