import datetime as dt
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
import discord
import active_event_mentions as m

class ActiveEventMentionsTests(unittest.IsolatedAsyncioTestCase):
    def test_content_preserves_other_text(self):
        self.assertEqual(m.revised_content("<@&1534651761246212238> <@&1533946244018344016>\nWelcome!"),m.MENTION+"\nWelcome!")
        self.assertEqual(m.revised_content(m.MENTION+"\nWelcome!"),m.MENTION+"\nWelcome!")

    async def test_only_active_owned_announcements_silently_edited(self):
        now=dt.datetime(2026,12,12,12,tzinfo=dt.timezone.utc)
        event=SimpleNamespace(id=111,name="Vecs | Road to Grandmaster",end_time=now+dt.timedelta(days=1),
            status=discord.EventStatus.scheduled,location="Corporeal Beast | W346",description="")
        expired=SimpleNamespace(**{**vars(event),"id":222,"end_time":now-dt.timedelta(days=1)})
        def message(mid,eid,author,title=event.name):
            card=discord.Embed(title=title,description=f"https://discord.com/events/{m.GUILD_ID}/{eid}")
            msg=SimpleNamespace(id=mid,author=SimpleNamespace(id=author),webhook_id=None,
                embeds=[card],components=[],content="<@&1534651761246212238>")
            async def edit(**kwargs):
                msg.content=kwargs["content"]
            msg.edit=AsyncMock(side_effect=edit)
            return msg
        good=message(1,111,77)
        old=message(2,222,77)
        manual=message(3,111,88)
        unrelated=message(4,111,77,"Weekly Winners #1")
        messages=[good,old,manual,unrelated]
        class Channel:
            id=m.EVENTS_CHANNEL_ID
            guild=SimpleNamespace(id=m.GUILD_ID)
            def permissions_for(self,member):
                return SimpleNamespace(view_channel=True,read_message_history=True)
            async def history(self,**kwargs):
                for msg in messages:
                    yield msg
            async def fetch_message(self,mid):
                return next(msg for msg in messages if msg.id==mid)
        guild=SimpleNamespace(id=m.GUILD_ID,me=object(),get_role=lambda rid:object(),
            fetch_channel=AsyncMock(return_value=Channel()),
            fetch_scheduled_events=AsyncMock(return_value=[event,expired]))
        bot=SimpleNamespace(user=SimpleNamespace(id=77),get_guild=lambda gid:guild)
        with patch.object(m.discord,"TextChannel",Channel):
            await m.reconcile(bot,now=now)
            await m.reconcile(bot,now=now)
        good.edit.assert_awaited_once()
        self.assertEqual(good.content,m.MENTION)
        self.assertEqual(good.edit.await_args.kwargs["allowed_mentions"].to_dict(),{"parse":[]})
        for msg in (old,manual,unrelated):
            msg.edit.assert_not_awaited()
