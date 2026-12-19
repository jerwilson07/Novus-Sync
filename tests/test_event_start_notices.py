import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import discord
import event_start_notices as n


class EventStartTests(unittest.IsolatedAsyncioTestCase):
    def event(self):
        start = datetime(2026, 12, 14, 15, tzinfo=timezone.utc)
        return NS(id=42, creator_id=77, start_time=start,
                  end_time=start+timedelta(hours=3), status=discord.EventStatus.scheduled)

    def test_notice_window_and_identity(self):
        e = self.event()
        self.assertFalse(n.notice_due(e,e.start_time-timedelta(seconds=1),77))
        self.assertTrue(n.notice_due(e,e.start_time,77))
        self.assertTrue(n.notice_due(e,e.start_time+timedelta(seconds=59),77))
        self.assertFalse(n.notice_due(e,e.start_time+timedelta(minutes=5),77))
        self.assertFalse(n.notice_due(e,e.start_time,99))
        e.status=discord.EventStatus.cancelled
        self.assertFalse(n.notice_due(e,e.start_time,77))

    async def test_silent_notification_survives_restart(self):
        channel=MagicMock(spec=discord.TextChannel)
        guild=NS(id=n.GUILD_ID,me=object(),fetch_channel=AsyncMock(return_value=channel))
        channel.id=n.GENERAL_CHAT_ID
        channel.guild=guild
        channel.permissions_for.return_value=NS(view_channel=True,send_messages=True)
        channel.send=AsyncMock(return_value=NS(id=100))
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"notices.sqlite3"
            e=self.event()
            self.assertTrue(await n.send_start_notice(guild,db,e,"Event starting"))
            self.assertFalse(await n.send_start_notice(guild,db,e,"Event starting"))
            channel.send.assert_awaited_once()
            kwargs=channel.send.call_args.kwargs
            self.assertEqual(kwargs["allowed_mentions"].to_dict(),{"parse":[]})
            self.assertTrue(kwargs["silent"])
            self.assertTrue(kwargs["suppress_embeds"])
            guild.fetch_channel.assert_awaited_with(n.GENERAL_CHAT_ID)

    async def test_uncertain_send_does_not_duplicate(self):
        channel=MagicMock(spec=discord.TextChannel)
        guild=NS(id=n.GUILD_ID,me=object(),fetch_channel=AsyncMock(return_value=channel))
        channel.id=n.GENERAL_CHAT_ID
        channel.guild=guild
        channel.permissions_for.return_value=NS(view_channel=True,send_messages=True)
        channel.send=AsyncMock(side_effect=TimeoutError("uncertain"))
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"notices.sqlite3"
            e=self.event()
            with self.assertRaises(TimeoutError):
                await n.send_start_notice(guild,db,e,"Event starting")
            self.assertFalse(await n.send_start_notice(guild,db,e,"Event starting"))
            channel.send.assert_awaited_once()

    async def test_sync_scheduler_delivers_only_verified_weekly_pair(self):
        import os
        import sqlite3
        from unittest.mock import patch
        from cogs import weekly_prize_claims as w

        now = datetime.now(timezone.utc)
        event = self.event()
        event.start_time = now-timedelta(seconds=1)
        event.end_time = now+timedelta(days=4)
        event.name = "BOTW & ROTW"
        event.url = "https://discord.com/events/1532817291048124466/42"
        event.description = ("**Boss of the Week:** The Corrupted Gauntlet\n"
                             "https://wiseoldman.net/competitions/123\n\n"
                             "**Raid of the Week:** Theatre Of Blood\n"
                             "https://wiseoldman.net/competitions/456")
        event.edit = AsyncMock(side_effect=lambda **kwargs: NS(description=kwargs["description"]))
        unrelated = NS(**{**vars(event), "id":43})
        invalid = NS(**{**vars(event), "id":44,
                        "description":event.description.replace("/456","/789")})
        cancelled = NS(**{**vars(event), "id":45,
                          "status":discord.EventStatus.cancelled})
        guild = NS(id=w.GUILD, emojis=[],
                   fetch_scheduled_events=AsyncMock(return_value=[unrelated, invalid, cancelled, event]))
        bot = NS(user=NS(id=77), get_guild=lambda _:guild)
        cog = NS(bot=bot)
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp)/"weekly.sqlite3")
            with patch.object(w,"DB",db), patch.dict(os.environ,{
                "NOVUS_DATA_DIR":os.getcwd(),
                "WOM_WEEKLY_PUBLICATION_ENABLED":"true",
                "WOM_WINNER_PREFLIGHT_ONLY":"false",
            }), patch.object(w,"send_start_notice",new_callable=AsyncMock,return_value=True) as send:
                w.initialize()
                with sqlite3.connect(db) as conn:
                    conn.executemany("INSERT INTO weekly_publication VALUES (?, 'event', ?)",
                                     [(123,42),(456,42),(1234,44),(4567,44)])
                await w.WeeklyPrizeClaims.start_notices.coro(cog)
                send.assert_awaited_once()
                self.assertIs(send.await_args.args[2],event)
                content = send.await_args.args[3]
                self.assertIn("[The Corrupted Gauntlet](<https://wiseoldman.net/competitions/123>)",content)
                self.assertIn("[Theatre of Blood](<https://wiseoldman.net/competitions/456>)",content)
                self.assertIn(event.url,content)
                self.assertTrue(content.startswith("## NOVUS | Weekly Competitions Are Live!\n\n"))
                self.assertIn("\n**BOTW:** ",content)
                self.assertIn("\n**ROTW:** ",content)
                self.assertIn("*Good luck, everyone!*",content)


    async def test_refresh_existing_verified_notice_without_reposting(self):
        import os
        import sqlite3
        from unittest.mock import patch
        from cogs import weekly_prize_claims as w

        now = datetime.now(timezone.utc)
        event = self.event()
        event.start_time = now-timedelta(minutes=30)
        event.end_time = now+timedelta(days=4)
        event.status = discord.EventStatus.active
        event.name = "BOTW & ROTW"
        event.url = "https://discord.com/events/1532817291048124466/42"
        event.description = ("**Boss of the Week:** The Corrupted Gauntlet\n"
                             "https://wiseoldman.net/competitions/123\n\n"
                             "**Raid of the Week:** Theatre Of Blood\n"
                             "https://wiseoldman.net/competitions/456")
        event.edit = AsyncMock(side_effect=lambda **kwargs: NS(description=kwargs["description"]))
        channel = MagicMock(spec=discord.TextChannel)
        guild = NS(id=w.GUILD, emojis=[], fetch_channel=AsyncMock(return_value=channel),
                   fetch_scheduled_events=AsyncMock(return_value=[event]))
        channel.id = n.GENERAL_CHAT_ID
        channel.guild = guild
        cog = NS(bot=NS(user=NS(id=77), get_guild=lambda _:guild))
        activities = [w.weekly_activity_text(guild, w.normalize_metric(name))
                      for name in ("The Corrupted Gauntlet", "Theatre Of Blood")]
        legacy = ("This week's **BOTW & ROTW** are officially underway! Good luck at "
                  + " and ".join(activities) + f". [View Event]({event.url})")
        message = NS(author=NS(id=77), content=legacy, edit=AsyncMock())
        channel.fetch_message = AsyncMock(return_value=message)
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp)/"weekly.sqlite3")
            with patch.object(w,"DB",db), patch.dict(os.environ,{
                "NOVUS_DATA_DIR":os.getcwd(),
                "WOM_WEEKLY_PUBLICATION_ENABLED":"true",
                "WOM_WINNER_PREFLIGHT_ONLY":"false",
            }), patch.object(w,"send_start_notice",new_callable=AsyncMock) as send:
                w.initialize()
                n.reserve_notice(db,event.id)
                with sqlite3.connect(db) as conn:
                    conn.executemany("INSERT INTO weekly_publication VALUES (?, 'event', ?)",
                                     [(123,42),(456,42)])
                    conn.execute("UPDATE event_start_notices SET message_id=100 WHERE event_id=42")
                await w.WeeklyPrizeClaims.start_notices.coro(cog)
                await w.WeeklyPrizeClaims.start_notices.coro(cog)
                send.assert_not_awaited()
                channel.fetch_message.assert_awaited_once_with(100)
                message.edit.assert_awaited_once()
                event.edit.assert_awaited_once()
                description = event.edit.await_args.kwargs["description"]
                self.assertEqual(set(event.edit.await_args.kwargs), {"description"})
                self.assertIn("[The Corrupted Gauntlet](https://wiseoldman.net/competitions/123)",description)
                self.assertIn("[Theatre of Blood](https://wiseoldman.net/competitions/456)",description)
                self.assertEqual(set(w.weekly_event_activities(description,{123,456})), {"Boss of the Week","Raid of the Week"})
                content = message.edit.await_args.kwargs["content"]
                self.assertIn("## NOVUS | Weekly Competitions Are Live!",content)
                self.assertIn("[The Corrupted Gauntlet](<https://wiseoldman.net/competitions/123>)",content)
                self.assertIn("[Theatre of Blood](<https://wiseoldman.net/competitions/456>)",content)
                self.assertEqual(message.edit.await_args.kwargs["allowed_mentions"].to_dict(),{"parse":[]})


    def test_native_event_description_accepts_legacy_and_linked_verified_pairs(self):
        from cogs import weekly_prize_claims as w
        cg = MagicMock()
        cg.name = "cg"
        cg.available = True
        cg.__str__.return_value = "<:cg:123>"
        tob = MagicMock()
        tob.name = "tob"
        tob.available = True
        tob.__str__.return_value = "<:tob:456>"
        guild = NS(emojis=[cg,tob])
        urls = (w.BASE+"123",w.BASE+"456")
        text = w.weekly_event_description(guild,{"BOTW":"the_corrupted_gauntlet","ROTW":"theatre_of_blood"},urls)
        self.assertIn("<:cg:123> **[The Corrupted Gauntlet]",text)
        self.assertIn("<:tob:456> **[Theatre of Blood]",text)
        self.assertTrue(text.endswith(w.WEEKLY_EVENT_END_LINE))
        self.assertEqual(w.weekly_event_activities(text,{123,456})["Raid of the Week"][2],456)
        self.assertFalse(w.weekly_event_activities(text,{123,789}))
        self.assertFalse(w.weekly_event_activities(text+"\nUnrelated note",{123,456}))
        self.assertFalse(w.weekly_event_activities(text.replace("Raid of the Week","Boss of the Week"),{123,456}))
