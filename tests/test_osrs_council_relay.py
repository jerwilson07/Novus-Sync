import datetime as dt
import io
import sqlite3
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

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

    async def test_run_scan_never_reads_deleted_council_thread(self):
        from unittest.mock import Mock
        guild=Mock()
        guild.me=NS(id=10)
        receiver=Mock(spec=discord.TextChannel)
        receiver.id=relay.TRANSCRIPT_RECEIVER
        public=Mock(spec=discord.TextChannel)
        public.id=relay.LEGACY_DEST
        receiver.permissions_for.return_value=NS(view_channel=True,read_message_history=True,manage_messages=True)
        public.permissions_for.return_value=NS(view_channel=True,send_messages=True,read_message_history=True,
            embed_links=True,attach_files=True,create_public_threads=True,send_messages_in_threads=True)
        guild.get_channel.side_effect=lambda cid: {relay.TRANSCRIPT_RECEIVER:receiver,relay.LEGACY_DEST:public}.get(cid)
        guild.fetch_channel=AsyncMock(side_effect=AssertionError("Council is gone"))
        self.cog.bot=NS(get_guild=lambda _:guild,intents=NS(message_content=True))
        self.cog.last_preflight=None
        self.cog.subscriptions=AsyncMock(return_value=relay.SOURCES)
        self.cog.enqueue_council_feed=AsyncMock()
        self.cog.deliver_direct_pending=AsyncMock()
        self.cog.cleanup_transcript_receiver=AsyncMock()
        self.cog.position_direct_changelogs=AsyncMock()
        self.cog.verify_existing_public_changelog=AsyncMock()
        await self.cog.run_scan()
        guild.fetch_channel.assert_not_awaited()
        self.cog.enqueue_council_feed.assert_awaited_once_with(receiver)
        self.cog.deliver_direct_pending.assert_awaited_once_with(receiver,public)
        self.cog.cleanup_transcript_receiver.assert_awaited_once_with(receiver,public)
        public.id=999
        await self.cog.run_scan()
        self.cog.deliver_direct_pending.assert_awaited_once_with(receiver,public)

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

    def direct_public(self):
        public=NS(id=relay.LEGACY_DEST)
        public.fetch_message=AsyncMock(side_effect=lambda id: NS(id=id,author=NS(id=55),channel=public,attachments=[]))
        self.cog.bot=NS(user=NS(id=55))
        self.cog.send_source=AsyncMock(return_value=[NS(id=888),NS(id=889)])
        return public

    async def test_transcripts_cleanup_only_verified_public_after_copy(self):
        m=message(relay.NEWS,self.when,1)
        unrelated=message(relay.NEWS,self.when+dt.timedelta(seconds=1),2,guild=999)
        f=self.feed(m,unrelated,receiver_id=relay.TRANSCRIPT_RECEIVER)
        public=self.direct_public()
        await self.cog.enqueue_council_feed(f)
        await self.cog.cleanup_transcript_receiver(f,public)
        m.delete.assert_not_called()
        await self.cog.deliver_direct_pending(f,public,self.now)
        m.delete.assert_not_called()
        self.cog.send_source.assert_awaited_once()
        self.assertIs(self.cog.send_source.await_args.args[0],public)
        await self.cog.cleanup_transcript_receiver(f,public)
        m.delete.assert_awaited_once()
        unrelated.delete.assert_not_called()
        self.assertEqual(self.cog.db.execute("SELECT * FROM council_receiver_cleanup").fetchall(),[])
        await self.cog.cleanup_transcript_receiver(f,public)
        m.delete.assert_awaited_once()

    async def test_transcripts_cleanup_rejects_changed_provenance(self):
        m=message(relay.NEWS,self.when,1)
        f=self.feed(m,receiver_id=relay.TRANSCRIPT_RECEIVER)
        public=self.direct_public()
        await self.cog.enqueue_council_feed(f)
        await self.cog.deliver_direct_pending(f,public,self.now)
        m.flags.is_crossposted=False
        with self.assertLogs(relay.log,level="WARNING"):
            await self.cog.cleanup_transcript_receiver(f,public)
        m.delete.assert_not_called()

    async def test_transcripts_cleanup_requires_complete_bot_authored_public_parts(self):
        m=message(relay.NEWS,self.when,1)
        f=self.feed(m,receiver_id=relay.TRANSCRIPT_RECEIVER)
        public=self.direct_public()
        public.fetch_message.side_effect=lambda id: NS(id=id,author=NS(id=999 if id==889 else 55),channel=public,attachments=[])
        await self.cog.enqueue_council_feed(f)
        await self.cog.deliver_direct_pending(f,public,self.now)
        with self.assertLogs(relay.log,level="WARNING"):
            await self.cog.cleanup_transcript_receiver(f,public)
        m.delete.assert_not_called()

    async def test_direct_failure_retains_original_and_reservation(self):
        m=message(relay.NEWS,self.when,1)
        f=self.feed(m,receiver_id=relay.TRANSCRIPT_RECEIVER)
        public=self.direct_public()
        self.cog.send_source.side_effect=RuntimeError("send interrupted")
        await self.cog.enqueue_council_feed(f)
        with self.assertLogs(relay.log,level="WARNING"):
            await self.cog.deliver_direct_pending(f,public,self.now)
            await self.cog.deliver_direct_pending(f,public,self.now)
        await self.cog.cleanup_transcript_receiver(f,public)
        m.delete.assert_not_called()
        self.cog.send_source.assert_awaited_once()
        self.assertEqual(self.cog.post_id(str(m.reference.message_id)),-1)

    async def test_direct_cleanup_requires_public_attachment_copy(self):
        m=message(relay.NEWS,self.when,1)
        file=NS(fp=io.BytesIO(b"x"*40),close=Mock())
        m.attachments=[NS(filename="image.png",size=40,to_file=AsyncMock(return_value=file))]
        f=self.feed(m,receiver_id=relay.TRANSCRIPT_RECEIVER)
        public=self.direct_public()
        await self.cog.enqueue_council_feed(f)
        await self.cog.deliver_direct_pending(f,public,self.now)
        with self.assertLogs(relay.log,level="WARNING"):
            await self.cog.cleanup_transcript_receiver(f,public)
        m.delete.assert_not_called()

    async def test_direct_media_failure_retries_without_reservation_or_partial_post(self):
        m=message(relay.NEWS,self.when,1)
        change=message(relay.CHANGE,self.when+dt.timedelta(seconds=1),2)
        file=NS(fp=io.BytesIO(b"valid"),close=Mock())
        first=NS(filename="first.png",size=5,to_file=AsyncMock(return_value=file))
        second=NS(filename="second.png",size=4,to_file=AsyncMock(side_effect=OSError("unavailable")))
        m.attachments=[first,second]
        f=self.feed(m,change,receiver_id=relay.TRANSCRIPT_RECEIVER)
        public=self.direct_public()
        self.cog.get_public_changelog_parent=AsyncMock(return_value=NS(id=9900))
        self.cog.changelog_thread=AsyncMock(return_value=NS(id=9901))
        self.cog.link_changelog=AsyncMock()
        await self.cog.enqueue_council_feed(f)
        with self.assertLogs(relay.log,level="WARNING"):
            await self.cog.deliver_direct_pending(f,public,self.now)
        self.assertIsNone(self.cog.post_id(str(m.reference.message_id)))
        self.assertIsNone(self.cog.post_id(str(change.reference.message_id)))
        self.cog.send_source.assert_not_awaited()
        self.cog.get_public_changelog_parent.assert_not_awaited()
        m.delete.assert_not_awaited()
        file.close.assert_called_once()
        first_file=NS(fp=io.BytesIO(b"valid"),close=Mock())
        second_file=NS(fp=io.BytesIO(b"good"),close=Mock())
        first.to_file.return_value=first_file
        second.to_file.side_effect=None
        second.to_file.return_value=second_file
        await self.cog.deliver_direct_pending(f,public,self.now)
        self.assertEqual([call.args[1]["source"] for call in self.cog.send_source.await_args_list],
                         [relay.NEWS,relay.CHANGE])
        self.assertEqual(self.cog.send_source.await_args_list[0].kwargs["prepared_files"],
                         [first_file,second_file])
        self.assertEqual(first_file.fp.tell(),0)
        self.assertEqual(second_file.fp.tell(),0)
        first_file.close.assert_called_once()
        second_file.close.assert_called_once()
        self.assertEqual(self.queued(),[])

    async def test_direct_changelog_waits_for_known_news_in_hold_window(self):
        change=message(relay.CHANGE,self.when,1)
        news=message(relay.NEWS,self.when+dt.timedelta(minutes=14),2)
        f=self.feed(change,news,receiver_id=relay.TRANSCRIPT_RECEIVER)
        public=self.direct_public()
        self.cog.get_public_changelog_parent=AsyncMock(return_value=NS(id=9900))
        self.cog.changelog_thread=AsyncMock(return_value=NS(id=9901))
        self.cog.link_changelog=AsyncMock()
        await self.cog.enqueue_council_feed(f)
        await self.cog.deliver_direct_pending(f,public,self.when+dt.timedelta(minutes=15))
        self.cog.send_source.assert_not_awaited()
        await self.cog.deliver_direct_pending(f,public,self.now)
        self.assertEqual([call.args[1]["source"] for call in self.cog.send_source.await_args_list],
                         [relay.NEWS,relay.CHANGE])

    async def test_direct_media_size_mismatch_never_reserves(self):
        m=message(relay.NEWS,self.when,1)
        file=NS(fp=io.BytesIO(b"partial"),close=Mock())
        m.attachments=[NS(filename="image.png",size=50,to_file=AsyncMock(return_value=file))]
        f=self.feed(m,receiver_id=relay.TRANSCRIPT_RECEIVER)
        public=self.direct_public()
        await self.cog.enqueue_council_feed(f)
        with self.assertLogs(relay.log,level="WARNING"):
            await self.cog.deliver_direct_pending(f,public,self.now)
        self.assertIsNone(self.cog.post_id(str(m.reference.message_id)))
        self.cog.send_source.assert_not_awaited()
        file.close.assert_called_once()

    async def test_direct_media_uses_original_url_when_proxy_fails(self):
        error=discord.NotFound(NS(status=404,reason="Not Found"),"missing")
        file=NS(fp=io.BytesIO(b"good"),close=Mock())
        attachment=NS(filename="image.png",size=4,to_file=AsyncMock(side_effect=[error,file]))
        result=await self.cog.prepare_direct_attachments(NS(attachments=[attachment]))
        self.assertEqual(result,[file])
        self.assertEqual([call.kwargs["use_cached"] for call in attachment.to_file.await_args_list],[True,False])
        self.assertEqual(file.fp.tell(),0)

    async def test_direct_changelog_cleanup_requires_correct_public_thread_button(self):
        from unittest.mock import Mock
        m=message(relay.CHANGE,self.when,1)
        f=self.feed(m,receiver_id=relay.TRANSCRIPT_RECEIVER)
        public=self.direct_public()
        name=relay.changelog_title(self.when.astimezone(relay.NY).date())
        thread=Mock(spec=discord.Thread)
        thread.id=999
        thread.parent_id=relay.LEGACY_DEST
        thread.name=name
        thread.is_private.return_value=False
        thread.fetch_message=AsyncMock(side_effect=lambda id: NS(id=id,author=NS(id=55),channel=thread,attachments=[]))
        parent=NS(id=8888,channel=public,author=NS(id=55),content=name,components=[])
        public.fetch_message.side_effect=lambda id: parent
        self.cog.get_public_changelog_parent=AsyncMock(return_value=parent)
        self.cog.changelog_thread=AsyncMock(return_value=thread)
        self.cog.link_changelog=AsyncMock()
        self.cog.bot.fetch_channel=AsyncMock(return_value=thread)
        await self.cog.enqueue_council_feed(f)
        await self.cog.deliver_direct_pending(f,public,self.now)
        self.cog.changelog_thread.assert_awaited_once_with(public,parent,name)
        self.cog.link_changelog.assert_awaited_once_with(parent,thread)
        with self.assertLogs(relay.log,level="WARNING"):
            await self.cog.cleanup_transcript_receiver(f,public)
        m.delete.assert_not_called()
        parent.components=[NS(children=[NS(url=f"https://discord.com/channels/{relay.GUILD}/{thread.id}")])]
        await self.cog.cleanup_transcript_receiver(f,public)
        m.delete.assert_awaited_once()

    async def test_same_day_changelog_reuses_existing_daily_card(self):
        public=self.direct_public()
        day=self.when.astimezone(relay.NY).date()
        name=relay.changelog_title(day)
        parent=NS(id=888,author=NS(id=55),content=name,embeds=[],attachments=[],created_at=self.when)
        async def history(**kwargs):
            yield parent
        public.history=history
        public.send=AsyncMock()
        public.fetch_message.side_effect=lambda id: parent
        first=await self.cog.get_public_changelog_parent(public,day)
        second=await self.cog.get_public_changelog_parent(public,day)
        self.assertEqual(first.id,second.id)
        public.send.assert_not_called()


    async def test_direct_batch_news_before_same_day_changelog(self):
        earlier=message(relay.CHANGE,self.when,1)
        later=message(relay.NEWS,self.when+dt.timedelta(seconds=30),2)
        f=self.feed(earlier,later,receiver_id=relay.TRANSCRIPT_RECEIVER)
        public=self.direct_public()
        parent=NS(id=9900)
        thread=NS(id=9901)
        self.cog.get_public_changelog_parent=AsyncMock(return_value=parent)
        self.cog.changelog_thread=AsyncMock(return_value=thread)
        self.cog.link_changelog=AsyncMock()
        self.cog.send_source.side_effect=[[NS(id=8800)],[NS(id=9902)]]
        await self.cog.enqueue_council_feed(f)
        await self.cog.deliver_direct_pending(f,public,self.now)
        self.assertEqual([c.args[1]["source"] for c in self.cog.send_source.await_args_list],
                         [relay.NEWS,relay.CHANGE])
        self.assertIs(self.cog.send_source.await_args_list[0].args[0],public)
        self.assertIs(self.cog.send_source.await_args_list[1].args[0],thread)

    async def test_late_news_moves_only_changelog_link_and_updates_receipts(self):
        from unittest.mock import Mock
        public=self.direct_public()
        day=self.when.astimezone(relay.NY).date()
        title=relay.changelog_title(day)
        url=f"https://discord.com/channels/{relay.GUILD}/999"
        def card(mid):
            return NS(id=mid,channel=public,author=NS(id=55),content=title,embeds=[],attachments=[],
                      components=[NS(children=[NS(url=url)])],delete=AsyncMock())
        old=card(100)
        new=card(300)
        thread=Mock(spec=discord.Thread)
        thread.id=999
        thread.parent_id=relay.LEGACY_DEST
        thread.name=title
        thread.is_private.return_value=False
        self.cog.bot.fetch_channel=AsyncMock(return_value=thread)
        public.send=AsyncMock(return_value=new)
        public.fetch_message.side_effect=lambda id:{100:old,300:new}[id]
        self.cog.setting(f"public_changelog_parent_v1:{day.isoformat()}","100")
        self.cog.setting("standalone_changelog:100","999")
        self.cog.db.execute("INSERT INTO direct_public_receipts VALUES (?,?,?,?,?)",
                            ("change",100,999,relay.CHANGE,self.when.isoformat()))
        self.cog.db.execute("INSERT INTO direct_public_receipts VALUES (?,?,?,?,?)",
                            ("news",200,None,relay.NEWS,self.when.isoformat()))
        self.cog.db.execute("INSERT INTO direct_public_parts VALUES (?,?,?)",("news",0,200))
        self.cog.db.execute("INSERT INTO relayed VALUES (?,?)",("change",100))
        await self.cog.position_direct_changelogs(public)
        public.send.assert_awaited_once()
        old.delete.assert_awaited_once()
        self.assertEqual(public.send.await_args.kwargs["view"].children[0].url,url)
        self.assertEqual(self.cog.get_setting(f"public_changelog_parent_v1:{day.isoformat()}"),"300")
        self.assertEqual(self.cog.get_setting("standalone_changelog:300"),"999")
        self.assertEqual(self.cog.post_id("change"),300)
        self.assertEqual(self.cog.db.execute("SELECT parent_id FROM direct_public_receipts WHERE source_key='change'").fetchone()[0],300)
        await self.cog.position_direct_changelogs(public)
        public.send.assert_awaited_once()
        old.delete.assert_awaited_once()

    async def test_changelog_already_below_news_does_not_move(self):
        public=self.direct_public()
        day=self.when.astimezone(relay.NY).date()
        self.cog.setting(f"public_changelog_parent_v1:{day.isoformat()}","300")
        self.cog.db.execute("INSERT INTO direct_public_receipts VALUES (?,?,?,?,?)",
                            ("news",200,None,relay.NEWS,self.when.isoformat()))
        self.cog.db.execute("INSERT INTO direct_public_parts VALUES (?,?,?)",("news",0,200))
        public.send=AsyncMock()
        await self.cog.position_direct_changelogs(public)
        public.send.assert_not_called()
        public.fetch_message.assert_not_called()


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
