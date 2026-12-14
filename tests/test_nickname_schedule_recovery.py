"""Restart recovery for nickname-only scheduling, without Discord traffic."""
import asyncio
import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from cogs import tasks_cog as t


class NicknameSlotTests(unittest.IsolatedAsyncioTestCase):
    async def test_latest_slot_recovered_then_skipped_after_restart(self):
        class Afternoon(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 13, 16, 15, tzinfo=tz)
        conn = MagicMock()
        conn.execute.return_value.fetchone.side_effect = [
            ("2026-12-13:00",), ("2026-12-13:12",)
        ]
        cog = SimpleNamespace(_nickname_pass_lock=asyncio.Lock(),
                              run_hourly_nickname_pass=AsyncMock(return_value={"updated": 1}),
                              _mark_one_time_delivery=MagicMock())
        with patch.object(t.datetime, "datetime", Afternoon), patch.object(t.sqlite3, "connect", return_value=conn):
            await t.TasksCog.nickname_only_loop.coro(cog)
            await t.TasksCog.nickname_only_loop.coro(cog)
        cog.run_hourly_nickname_pass.assert_awaited_once()
        cog._mark_one_time_delivery.assert_called_once_with(
            f"nickname_schedule_last_slot:{t.NOVUS_GUILD_ID}", "2026-12-13:12")

    async def test_failed_pass_keeps_slot_eligible(self):
        conn = MagicMock()
        conn.execute.return_value.fetchone.return_value = None
        cog = SimpleNamespace(_nickname_pass_lock=asyncio.Lock(),
                              run_hourly_nickname_pass=AsyncMock(side_effect=[None, {"discord_error": 1}, {}]),
                              _mark_one_time_delivery=MagicMock())
        with patch.object(t.sqlite3, "connect", return_value=conn):
            with self.assertLogs(t.logger, level="WARNING"):
                await t.TasksCog.nickname_only_loop.coro(cog)
                await t.TasksCog.nickname_only_loop.coro(cog)
            cog._mark_one_time_delivery.assert_not_called()
            await t.TasksCog.nickname_only_loop.coro(cog)
        self.assertEqual(cog.run_hourly_nickname_pass.await_count, 3)
        cog._mark_one_time_delivery.assert_called_once()
