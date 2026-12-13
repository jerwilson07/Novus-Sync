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
