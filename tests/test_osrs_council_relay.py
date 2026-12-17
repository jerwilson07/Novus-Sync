import datetime as dt
import sqlite3
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from cogs import osrs_news_relay as relay


def message(source, when, feed_offset=0, body="Official update", guild=relay.OSRS):
    key=discord.utils.time_snowflake(when)
    return NS(id=key+feed_offset, webhook_id=1, flags=NS(is_crossposted=True),
              reference=NS(guild_id=guild,channel_id=source,message_id=key),
              content=body,components=[],embeds=[],attachments=[])


class CouncilRelayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cog=relay.OSRSNewsRelay.__new__(relay.OSRSNewsRelay)
        self.cog.db=sqlite3.connect(":memory:")
        self.cog.db.execute("CREATE TABLE relay_settings (name TEXT PRIMARY KEY,value TEXT NOT NULL)")
        self.cog.db.execute("CREATE TABLE relayed (source_key TEXT PRIMARY KEY,post_id INTEGER NOT NULL)")
        self.cog.initialize_council_queue()
        self.when=relay.COUNCIL_CUTOVER+dt.timedelta(minutes=5)
        self.now=self.when+dt.timedelta(hours=1)
        self.dest=NS(id=relay.DEST,archived=False)
        self.cog.send_source=AsyncMock(return_value=NS(id=777))

    def tearDown(self):
        self.cog.db.close()

    def feed(self,*messages):
        async def history(**kwargs):
            for m in messages:
                if m.id>kwargs["after"].id:
                    yield m
        return NS(history=history,fetch_message=AsyncMock(side_effect=lambda id: next(m for m in messages if m.id==id)))

    def queued(self):
        return self.cog.db.execute("SELECT source_key FROM council_relay_pending").fetchall()

    async def test_only_new_verified_official_sources_and_cursor(self):
        old=message(relay.NEWS,relay.COUNCIL_CUTOVER-dt.timedelta(minutes=1),feed_offset=999999999999)
        fake=message(relay.NEWS,self.when,1,guild=999)
        real=message(relay.NEWS,self.when+dt.timedelta(seconds=1),2)
        duplicate=message(relay.NEWS,self.when+dt.timedelta(seconds=1),3)
        feed=self.feed(old,fake,real,duplicate)
        await self.cog.enqueue_council_feed(feed)
        self.assertEqual(self.queued(),[(str(real.reference.message_id),)])
        self.assertEqual(int(self.cog.get_setting("council_feed_cursor_v1")),max(x.id for x in (old,fake,real,duplicate)))
        await self.cog.enqueue_council_feed(feed)
        self.assertEqual(len(self.queued()),1)

    async def test_live_news_delivered_to_exact_thread_once(self):
        m=message(relay.NEWS,self.when,2)
        f=self.feed(m)
        await self.cog.enqueue_council_feed(f)
        await self.cog.deliver_council_pending(f,self.dest,self.now)
        self.cog.send_source.assert_awaited_once()
        self.assertIs(self.cog.send_source.await_args.args[0],self.dest)
        self.assertEqual(self.cog.post_id(str(m.reference.message_id)),777)
        self.assertEqual(self.queued(),[])
        await self.cog.deliver_council_pending(f,self.dest,self.now)
        self.cog.send_source.assert_awaited_once()

    async def test_hold_and_prior_delivery_protects_against_replay(self):
        m=message(relay.NEWS,self.when)
        f=self.feed(m)
        await self.cog.enqueue_council_feed(f)
        await self.cog.deliver_council_pending(f,self.dest,self.when+dt.timedelta(minutes=1))
        self.cog.send_source.assert_not_called()
        self.cog.db.execute("INSERT INTO relayed VALUES (?,?)",(str(m.reference.message_id),123))
        await self.cog.deliver_council_pending(f,self.dest,self.now)
        self.cog.send_source.assert_not_called()
        self.assertEqual(self.queued(),[])

    async def test_changelog_direct_no_nested_thread_and_one_heading(self):
        a=message(relay.CHANGE,self.when)
        b=message(relay.CHANGE,self.when+dt.timedelta(seconds=1))
        f=self.feed(a,b)
        await self.cog.enqueue_council_feed(f)
        await self.cog.deliver_council_pending(f,self.dest,self.now)
        self.assertEqual(self.cog.send_source.await_count,2)
        x,y=self.cog.send_source.await_args_list
        self.assertIs(x.args[0],self.dest)
        self.assertIs(y.args[0],self.dest)
        self.assertTrue(x.kwargs["changelog"] and y.kwargs["changelog"])
        self.assertEqual(x.kwargs["heading"],relay.changelog_title(self.when.astimezone(relay.NY).date()))
        self.assertIsNone(y.kwargs["heading"])

    async def test_uncertain_send_keeps_reservation_and_does_not_retry(self):
        m=message(relay.NEWS,self.when)
        f=self.feed(m)
        await self.cog.enqueue_council_feed(f)
        self.cog.send_source.side_effect=RuntimeError("interrupted delivery")
        with self.assertLogs(relay.log,level="WARNING"):
            await self.cog.deliver_council_pending(f,self.dest,self.now)
        self.assertEqual(self.cog.post_id(str(m.reference.message_id)),-1)
        self.assertEqual(len(self.queued()),1)
        with self.assertLogs(relay.log,level="WARNING"):
            await self.cog.deliver_council_pending(f,self.dest,self.now)
        self.cog.send_source.assert_awaited_once()

    async def test_provenance_changed_before_delivery_retains_queue(self):
        m=message(relay.NEWS,self.when)
        f=self.feed(m)
        await self.cog.enqueue_council_feed(f)
        m.reference.guild_id=1
        with self.assertLogs(relay.log,level="WARNING"):
            await self.cog.deliver_council_pending(f,self.dest,self.now)
        self.cog.send_source.assert_not_called()
        self.assertEqual(len(self.queued()),1)

    async def test_real_source_renderer_posts_full_changelog_with_heading_silently(self):
        self.dest.send=AsyncMock(return_value=NS(id=777))
        m=message(relay.CHANGE,self.when,body="Official details\nFull content")
        item=relay.record(m)
        await relay.OSRSNewsRelay.send_source(self.cog,self.dest,item,changelog=True,heading="Changelog | December 17th")
        call=self.dest.send.await_args.kwargs
        self.assertEqual(call["embeds"][0].description,"# Changelog | December 17th\n\nOfficial details\nFull content")
        self.assertFalse(call["allowed_mentions"].everyone)

    async def test_run_scan_validates_existing_destination_and_routes(self):
        from unittest.mock import Mock
        guild=Mock()
        guild.me=NS(id=10)
        guild.get_channel.return_value=Mock(spec=discord.TextChannel)
        dest=Mock(spec=discord.Thread)
        dest.id=relay.DEST
        dest.parent_id=relay.COUNCIL_PARENT
        dest.name="OSRS Updates"
        dest.is_private.return_value=False
        dest.locked=False
        dest.permissions_for.return_value=NS(view_channel=True,send_messages_in_threads=True,
                                            read_message_history=True,embed_links=True,attach_files=True)
        guild.fetch_channel=AsyncMock(return_value=dest)
        reviews=NS(council_log_destination=AsyncMock(return_value=dest))
        self.cog.bot=NS(get_guild=lambda _:guild,get_cog=lambda _:reviews,
                        intents=NS(message_content=True))
        self.cog.last_preflight=None
        self.cog.subscriptions=AsyncMock(return_value=relay.SOURCES)
        self.cog.enqueue_council_feed=AsyncMock()
        self.cog.deliver_council_pending=AsyncMock()
        await self.cog.run_scan()
        guild.fetch_channel.assert_awaited_once_with(relay.DEST)
        reviews.council_log_destination.assert_awaited_once_with(guild,"OSRS Updates",create_if_missing=False)
        self.cog.deliver_council_pending.assert_awaited_once()
        self.assertIs(self.cog.deliver_council_pending.await_args.args[1],dest)
        self.cog.subscriptions.return_value={relay.NEWS}
        await self.cog.run_scan()
        self.cog.deliver_council_pending.assert_awaited_once()
        dest.parent_id=999
        await self.cog.run_scan()
        self.cog.deliver_council_pending.assert_awaited_once()
