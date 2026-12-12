import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import datetime as dt
import vecs_gm_event as e

class EventTests(unittest.IsolatedAsyncioTestCase):
    async def test_create_once_and_verify(self):
        with tempfile.TemporaryDirectory() as root:
            db=Path(root)/"test.db"
            event=SimpleNamespace(id=123,creator_id=77,name=e.TITLE,start_time=e.START,
                end_time=e.END,location=e.LOCATION,description=e.DESCRIPTION)
            guild=SimpleNamespace(id=e.GUILD,me=SimpleNamespace(guild_permissions=SimpleNamespace(create_events=True)),
                fetch_scheduled_events=AsyncMock(return_value=[]),
                create_scheduled_event=AsyncMock(return_value=event),
                fetch_scheduled_event=AsyncMock(return_value=event))
            bot=SimpleNamespace(user=SimpleNamespace(id=77),get_guild=lambda g:guild)
            now=e.START-dt.timedelta(days=1)
            with patch.object(e,"announce",new_callable=AsyncMock) as announce:
                await e.publish(bot,db,now=now)
                await e.publish(bot,db,now=now)
                self.assertEqual(announce.await_count,2)
            guild.create_scheduled_event.assert_awaited_once()

    async def test_conflicting_event_refused(self):
        with tempfile.TemporaryDirectory() as root:
            guild=SimpleNamespace(id=e.GUILD,me=object(),
                fetch_scheduled_events=AsyncMock(return_value=[SimpleNamespace(name="Vecs Grandmaster",start_time=e.START)]),
                create_scheduled_event=AsyncMock())
            bot=SimpleNamespace(get_guild=lambda g:guild)
            await e.publish(bot,Path(root)/"test.db",now=e.START-dt.timedelta(days=1))
            guild.create_scheduled_event.assert_not_awaited()

    async def test_announcement_once_with_event_link(self):
        with tempfile.TemporaryDirectory() as root:
            db=Path(root)/"test.db"
            event=SimpleNamespace(id=123,name=e.TITLE,start_time=e.START,
                end_time=e.END,location=e.LOCATION,description=e.DESCRIPTION)
            posts=[]
            class Channel:
                id=e.EVENTS_CHANNEL
                guild=SimpleNamespace(id=e.GUILD)
                def permissions_for(self,member):
                    return SimpleNamespace(view_channel=True,read_message_history=True,
                        send_messages=True,embed_links=True)
                async def history(self,**kwargs):
                    for post in posts:
                        yield post
                async def send(self,**kwargs):
                    post=SimpleNamespace(id=456,author=SimpleNamespace(id=77),
                        content="",embeds=[kwargs["embed"]])
                    posts.append(post)
                    return post
                async def fetch_message(self,mid):
                    return posts[0]
            channel=Channel()
            guild=SimpleNamespace(id=e.GUILD,me=object(),
                fetch_channel=AsyncMock(return_value=channel),get_role=lambda rid:None)
            bot=SimpleNamespace(user=SimpleNamespace(id=77))
            with patch.object(e.discord,"TextChannel",Channel):
                await e.announce(bot,guild,db,event)
                await e.announce(bot,guild,db,event)
            self.assertEqual(len(posts),1)
            self.assertIn("https://discord.com/events/",posts[0].embeds[0].description)
            self.assertIn("steal my KC ;)",posts[0].embeds[0].description)

    async def test_live_event_world_edit_once(self):
        old=SimpleNamespace(id=e.LIVE_EVENT_ID,creator_id=77,name=e.TITLE,
            start_time=e.START,end_time=e.END,location=e.LEGACY_LOCATION,
            description=e.DESCRIPTION,edit=AsyncMock())
        updated=SimpleNamespace(**{**vars(old),"location":e.LOCATION})
        guild=SimpleNamespace(fetch_scheduled_event=AsyncMock(return_value=updated))
        bot=SimpleNamespace(user=SimpleNamespace(id=77))
        self.assertIs(await e.update_location(bot,guild,old),updated)
        self.assertIs(await e.update_location(bot,guild,updated),updated)
        old.edit.assert_awaited_once_with(location=e.LOCATION,reason="Authorized World 346 location update")

    async def test_existing_announcement_world_edit_without_ping(self):
        with tempfile.TemporaryDirectory() as root:
            event=SimpleNamespace(id=e.LIVE_EVENT_ID,name=e.TITLE,start_time=e.START,
                end_time=e.END,location=e.LOCATION,description=e.DESCRIPTION)
            card=e.discord.Embed(title=e.TITLE,description=f"**Where:** {e.LEGACY_LOCATION}\n[Event](https://discord.com/events/{e.GUILD}/{event.id})")
            message=SimpleNamespace(id=e.LIVE_MESSAGE_ID,author=SimpleNamespace(id=77),
                webhook_id=None,content="",embeds=[card])
            async def edit(**kwargs):
                message.embeds=[kwargs["embed"]]
            message.edit=AsyncMock(side_effect=edit)
            class Channel:
                id=e.EVENTS_CHANNEL
                guild=SimpleNamespace(id=e.GUILD)
                def permissions_for(self,member):
                    return SimpleNamespace(view_channel=True,read_message_history=True,send_messages=True,embed_links=True)
                async def history(self,**kwargs):
                    yield message
                async def fetch_message(self,mid):
                    return message
                send=AsyncMock()
            channel=Channel()
            guild=SimpleNamespace(id=e.GUILD,me=object(),fetch_channel=AsyncMock(return_value=channel))
            bot=SimpleNamespace(user=SimpleNamespace(id=77))
            with patch.object(e.discord,"TextChannel",Channel):
                await e.announce(bot,guild,Path(root)/"test.db",event)
                await e.announce(bot,guild,Path(root)/"test.db",event)
            message.edit.assert_awaited_once()
            channel.send.assert_not_awaited()
            self.assertIn("**Where:** Corporeal Beast | W346",message.embeds[0].description)
            self.assertEqual(message.edit.await_args.kwargs["allowed_mentions"].to_dict(),{"parse":[]})
