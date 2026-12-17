import datetime as dt
import sqlite3
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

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
        self.cog.send_intake=AsyncMock(return_value=[NS(id=777)])

    def tearDown(self):
        self.cog.db.close()

    def feed(self,*messages,receiver_id=relay.FEED):
        async def history(**kwargs):
            for m in messages:
                if m.id>kwargs["after"].id:
                    yield m
        receiver=NS(id=receiver_id,history=history,fetch_message=AsyncMock(side_effect=lambda id: next(m for m in messages if m.id==id)))
        for m in messages:
            m.channel=receiver
            m.delete=AsyncMock()
        return receiver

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
        self.cog.send_intake.assert_awaited_once()
        self.assertIs(self.cog.send_intake.await_args.args[0],self.dest)
        self.assertEqual(self.cog.post_id(str(m.reference.message_id)),777)
        self.assertEqual(self.queued(),[])
        await self.cog.deliver_council_pending(f,self.dest,self.now)
        self.cog.send_intake.assert_awaited_once()

    async def test_intake_is_immediate_even_during_public_hold(self):
        m=message(relay.NEWS,self.when)
        f=self.feed(m)
        await self.cog.enqueue_council_feed(f)
        await self.cog.deliver_council_pending(f,self.dest,self.when+dt.timedelta(minutes=1))
        self.cog.send_intake.assert_awaited_once()
        self.assertEqual(self.queued(),[])

    async def test_prior_delivery_protects_against_replay(self):
        m=message(relay.NEWS,self.when)
        f=self.feed(m)
        await self.cog.enqueue_council_feed(f)
        self.cog.db.execute("INSERT INTO relayed VALUES (?,?)",(str(m.reference.message_id),123))
        await self.cog.deliver_council_pending(f,self.dest,self.now)
        self.cog.send_intake.assert_not_called()
        self.assertEqual(self.queued(),[])

    async def test_changelog_intakes_original_sections_in_same_thread(self):
        a=message(relay.CHANGE,self.when)
        b=message(relay.CHANGE,self.when+dt.timedelta(seconds=1))
        f=self.feed(a,b)
        await self.cog.enqueue_council_feed(f)
        await self.cog.deliver_council_pending(f,self.dest,self.now)
        self.assertEqual(self.cog.send_intake.await_count,2)
        x,y=self.cog.send_intake.await_args_list
        self.assertIs(x.args[0],self.dest)
        self.assertIs(y.args[0],self.dest)
        self.assertEqual(x.args[1]["source"],relay.CHANGE)
        self.assertEqual(y.args[1]["source"],relay.CHANGE)

    async def test_uncertain_send_keeps_reservation_and_does_not_retry(self):
        m=message(relay.NEWS,self.when)
        f=self.feed(m)
        await self.cog.enqueue_council_feed(f)
        self.cog.send_intake.side_effect=RuntimeError("interrupted delivery")
        with self.assertLogs(relay.log,level="WARNING"):
            await self.cog.deliver_council_pending(f,self.dest,self.now)
        self.assertEqual(self.cog.post_id(str(m.reference.message_id)),-1)
        self.assertEqual(len(self.queued()),1)
        with self.assertLogs(relay.log,level="WARNING"):
            await self.cog.deliver_council_pending(f,self.dest,self.now)
        self.cog.send_intake.assert_awaited_once()

    async def test_provenance_changed_before_delivery_retains_queue(self):
        m=message(relay.NEWS,self.when)
        f=self.feed(m)
        await self.cog.enqueue_council_feed(f)
        m.reference.guild_id=1
        with self.assertLogs(relay.log,level="WARNING"):
            await self.cog.deliver_council_pending(f,self.dest,self.now)
        self.cog.send_intake.assert_not_called()
        self.assertEqual(len(self.queued()),1)

    async def test_real_source_renderer_posts_full_changelog_with_heading_silently(self):
        self.dest.send=AsyncMock(return_value=NS(id=777))
        m=message(relay.CHANGE,self.when,body="Official details\nFull content")
        item=relay.record(m)
        await relay.OSRSNewsRelay.send_source(self.cog,self.dest,item,changelog=True,heading="Changelog | December 17th")
        call=self.dest.send.await_args.kwargs
        self.assertEqual(call["embeds"][0].description,"# Changelog | December 17th\n\nOfficial details\nFull content")
        self.assertFalse(call["allowed_mentions"].everyone)

    async def test_real_intake_preserves_raw_text_and_silences_mentions(self):
        self.dest.send=AsyncMock(return_value=NS(id=777))
        m=message(relay.NEWS,self.when,body="@Game News\nOfficial details")
        item=relay.record(m)
        self.cog.send_source=relay.OSRSNewsRelay.send_source.__get__(self.cog)
        parts=await relay.OSRSNewsRelay.send_intake(self.cog,self.dest,item)
        self.assertEqual([x.id for x in parts],[777])
        call=self.dest.send.await_args.kwargs
        self.assertEqual(call["content"],"@Game News\nOfficial details")
        self.assertFalse(call["allowed_mentions"].everyone)
        self.assertFalse(call["allowed_mentions"].roles)

    async def test_run_scan_validates_existing_destination_and_routes(self):
        from unittest.mock import Mock
        guild=Mock()
        guild.me=NS(id=10)
        receiver=Mock(spec=discord.TextChannel)
        receiver.id=relay.FEED
        guild.get_channel.side_effect=lambda cid: receiver if cid==relay.FEED else None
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
        self.assertEqual(self.cog.deliver_council_pending.await_count,2)
        dest.parent_id=999
        await self.cog.run_scan()
        self.assertEqual(self.cog.deliver_council_pending.await_count,2)

    async def test_migration_preserves_existing_sqlite_queue(self):
        self.cog.db.execute("DROP TABLE council_relay_pending")
        self.cog.db.execute("CREATE TABLE council_relay_pending (source_key TEXT PRIMARY KEY, feed_message_id INTEGER NOT NULL, source_channel INTEGER NOT NULL, published_at TEXT NOT NULL)")
        self.cog.db.execute("INSERT INTO council_relay_pending VALUES (?,?,?,?)",("key",123,relay.NEWS,self.when.isoformat()))
        self.cog.initialize_council_queue()
        self.assertEqual(self.cog.db.execute("SELECT source_key,feed_channel_id FROM council_relay_pending").fetchone(),("key",relay.FEED))

    async def test_duplicate_received_during_migration_prefers_transcripts(self):
        old=message(relay.NEWS,self.when,1)
        new=message(relay.NEWS,self.when,2)
        old_feed=self.feed(old)
        new_feed=self.feed(new,receiver_id=relay.TRANSCRIPT_RECEIVER)
        await self.cog.enqueue_council_feed(old_feed)
        await self.cog.enqueue_council_feed(new_feed)
        self.assertEqual(self.cog.db.execute("SELECT feed_message_id,feed_channel_id FROM council_relay_pending").fetchone(),(new.id,relay.TRANSCRIPT_RECEIVER))
        await self.cog.deliver_council_pending(old_feed,self.dest,self.now)
        self.cog.send_intake.assert_not_called()
        await self.cog.deliver_council_pending(new_feed,self.dest,self.now)
        self.cog.send_intake.assert_awaited_once()
        self.assertEqual(self.cog.post_id(str(new.reference.message_id)),777)
        self.assertEqual(self.queued(),[])

    async def test_transcripts_cleanup_only_verified_intake_after_copy(self):
        m=message(relay.NEWS,self.when,1)
        unrelated=message(relay.NEWS,self.when+dt.timedelta(seconds=1),2,guild=999)
        f=self.feed(m,unrelated,receiver_id=relay.TRANSCRIPT_RECEIVER)
        self.cog.bot=NS(user=NS(id=55))
        self.dest.fetch_message=AsyncMock(return_value=NS(id=777,author=NS(id=55),channel=self.dest))
        await self.cog.enqueue_council_feed(f)
        await self.cog.cleanup_transcript_receiver(f,self.dest)
        m.delete.assert_not_called()
        await self.cog.deliver_council_pending(f,self.dest,self.now)
        await self.cog.cleanup_transcript_receiver(f,self.dest)
        m.delete.assert_awaited_once()
        unrelated.delete.assert_not_called()
        self.assertEqual(self.cog.db.execute("SELECT * FROM council_receiver_cleanup").fetchall(),[])
        await self.cog.cleanup_transcript_receiver(f,self.dest)
        m.delete.assert_awaited_once()

    async def test_transcripts_cleanup_rejects_changed_provenance(self):
        m=message(relay.CHANGE,self.when,1)
        f=self.feed(m,receiver_id=relay.TRANSCRIPT_RECEIVER)
        self.cog.bot=NS(user=NS(id=55))
        self.dest.fetch_message=AsyncMock(return_value=NS(id=777,author=NS(id=55),channel=self.dest))
        await self.cog.enqueue_council_feed(f)
        await self.cog.deliver_council_pending(f,self.dest,self.now)
        m.flags.is_crossposted=False
        with self.assertLogs(relay.log,level="WARNING"):
            await self.cog.cleanup_transcript_receiver(f,self.dest)
        m.delete.assert_not_called()

    async def test_transcripts_cleanup_requires_complete_bot_authored_intake(self):
        m=message(relay.NEWS,self.when,1)
        f=self.feed(m,receiver_id=relay.TRANSCRIPT_RECEIVER)
        self.cog.bot=NS(user=NS(id=55))
        self.dest.fetch_message=AsyncMock(return_value=NS(id=777,author=NS(id=999),channel=self.dest))
        await self.cog.enqueue_council_feed(f)
        await self.cog.deliver_council_pending(f,self.dest,self.now)
        with self.assertLogs(relay.log,level="WARNING"):
            await self.cog.cleanup_transcript_receiver(f,self.dest)
        m.delete.assert_not_called()

    async def test_transcripts_receiver_works_without_loggedmsgs(self):
        from unittest.mock import Mock
        guild=Mock()
        guild.me=NS(id=10)
        receiver=Mock(spec=discord.TextChannel)
        receiver.id=relay.TRANSCRIPT_RECEIVER
        guild.get_channel.side_effect=lambda cid: receiver if cid==relay.TRANSCRIPT_RECEIVER else None
        dest=Mock(spec=discord.Thread)
        dest.id=relay.DEST
        dest.parent_id=relay.COUNCIL_PARENT
        dest.is_private.return_value=False
        dest.locked=False
        dest.permissions_for.return_value=NS(view_channel=True,send_messages_in_threads=True,
                                            read_message_history=True,embed_links=True,attach_files=True)
        guild.fetch_channel=AsyncMock(return_value=dest)
        reviews=NS(council_log_destination=AsyncMock(return_value=dest))
        self.cog.bot=NS(get_guild=lambda _:guild,get_cog=lambda _:reviews,intents=NS(message_content=True))
        self.cog.last_preflight=None
        self.cog.subscriptions=AsyncMock(return_value=relay.SOURCES)
        self.cog.enqueue_council_feed=AsyncMock()
        self.cog.deliver_council_pending=AsyncMock()
        self.cog.cleanup_transcript_receiver=AsyncMock()
        await self.cog.run_scan()
        self.cog.enqueue_council_feed.assert_awaited_once_with(receiver)
        self.cog.cleanup_transcript_receiver.assert_awaited_once_with(receiver,dest)
        self.assertIs(self.cog.deliver_council_pending.await_args.args[0],receiver)


class PublicRelayTests(unittest.IsolatedAsyncioTestCase):
    tearDown = CouncilRelayTests.tearDown
    feed = CouncilRelayTests.feed
    def setUp(self):
        CouncilRelayTests.setUp(self)
        self.public=NS(id=relay.LEGACY_DEST, send=AsyncMock(return_value=NS(id=888)),
                       fetch_message=AsyncMock(return_value=NS(id=888,author=NS(id=55))))
        self.dest.fetch_message=AsyncMock(return_value=NS(id=777,author=NS(id=55),channel=self.dest,
            content="@Game News\nCouncil-only update",components=[],embeds=[],attachments=[]))
        self.cog.bot=NS(user=NS(id=55))
        self.cog.changelog_thread=AsyncMock(return_value=NS(id=999))
        self.cog.link_changelog=AsyncMock()

    async def make_council_delivery(self, source=relay.NEWS):
        m=message(source,self.when)
        f=self.feed(m)
        await self.cog.enqueue_council_feed(f)
        await self.cog.deliver_council_pending(f,self.dest,self.now)
        self.cog.send_source.reset_mock()
        self.cog.send_source.return_value=NS(id=888)
        return f,m

    async def test_public_news_only_after_verified_council_delivery(self):
        f,m=await self.make_council_delivery()
        await self.cog.deliver_public_pending(self.dest,self.public,self.now)
        self.cog.send_source.assert_awaited_once()
        self.assertIs(self.cog.send_source.await_args.args[0],self.public)
        self.dest.fetch_message.assert_awaited_once_with(777)
        self.assertEqual(self.cog.send_source.await_args.args[1]["body"],"Council-only update")
        self.assertEqual(f.fetch_message.await_count,1)  # intake only; no feed reread
        await self.cog.deliver_public_pending(self.dest,self.public,self.now)
        self.cog.send_source.assert_awaited_once()

    async def test_public_hold_is_after_intake(self):
        f,m=await self.make_council_delivery()
        await self.cog.deliver_public_pending(self.dest,self.public,self.when+dt.timedelta(minutes=1))
        self.cog.send_source.assert_not_called()
        self.dest.fetch_message.assert_not_called()

    async def test_missing_intake_parts_never_falls_back_to_feed(self):
        f,m=await self.make_council_delivery()
        self.cog.db.execute("DELETE FROM council_intake_parts")
        with self.assertLogs(relay.log,level="WARNING"):
            await self.cog.deliver_public_pending(self.dest,self.public,self.now)
        self.cog.send_source.assert_not_called()
        self.assertEqual(f.fetch_message.await_count,1)

    async def test_public_reconstructs_all_intake_parts(self):
        f,m=await self.make_council_delivery()
        key=str(m.reference.message_id)
        self.cog.db.execute("INSERT INTO council_intake_parts VALUES (?,?,?)",(key,1,778))
        first=self.dest.fetch_message.return_value
        second=NS(id=778,author=NS(id=55),channel=self.dest,content="\nNext section",
                  components=[],embeds=[],attachments=[])
        self.dest.fetch_message.side_effect=[first,second]
        await self.cog.deliver_public_pending(self.dest,self.public,self.now)
        self.assertEqual(self.cog.send_source.await_args.args[1]["body"],"Council-only update\nNext section")

    async def test_no_public_delivery_of_unpublished_council_news(self):
        m=message(relay.NEWS,self.when)
        f=self.feed(m)
        await self.cog.enqueue_council_feed(f)
        await self.cog.deliver_public_pending(self.dest,self.public,self.now)
        self.cog.send_source.assert_not_called()

    async def test_public_delivery_rejects_non_bot_council_message(self):
        f,m=await self.make_council_delivery()
        self.dest.fetch_message.return_value.author.id=123
        with self.assertLogs(relay.log,level="WARNING"):
            await self.cog.deliver_public_pending(self.dest,self.public,self.now)
        self.cog.send_source.assert_not_called()

    async def test_public_changelog_keeps_existing_thread_layout(self):
        f,m=await self.make_council_delivery(relay.CHANGE)
        await self.cog.deliver_public_pending(self.dest,self.public,self.now)
        self.public.send.assert_awaited_once()
        self.assertEqual(self.public.send.await_args.args[0],relay.changelog_title(self.when.astimezone(relay.NY).date()))
        self.cog.changelog_thread.assert_awaited_once()
        self.cog.link_changelog.assert_awaited_once()
        self.assertTrue(self.cog.send_source.await_args.kwargs["changelog"])

    async def test_public_uncertain_delivery_never_automatically_resends(self):
        f,m=await self.make_council_delivery()
        self.cog.send_source.side_effect=RuntimeError("interrupted send")
        with self.assertLogs(relay.log,level="WARNING"):
            await self.cog.deliver_public_pending(self.dest,self.public,self.now)
            await self.cog.deliver_public_pending(self.dest,self.public,self.now)
        self.cog.send_source.assert_awaited_once()
        self.assertEqual(self.cog.db.execute("SELECT post_id FROM public_relay_pending").fetchone()[0],-1)

    async def test_wrong_public_destination_never_sends(self):
        f,m=await self.make_council_delivery()
        self.public.id=1
        with self.assertRaises(ValueError):
            await self.cog.deliver_public_pending(self.dest,self.public,self.now)
        self.cog.send_source.assert_not_called()
