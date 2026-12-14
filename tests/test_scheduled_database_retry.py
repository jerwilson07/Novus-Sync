"""Regression checks for scheduled database failures; no Discord or WOM traffic."""
import datetime
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from cogs import tasks_cog as t


class ScheduledDatabaseRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_noon_configuration_failure_does_not_stop_loop(self):
        cog = SimpleNamespace(
            bot=SimpleNamespace(wait_until_ready=AsyncMock()),
            _historical_rank_icons_done=True,
        )
        class Noon(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 13, 12, 15, tzinfo=tz)
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = []
        with patch.object(t.datetime, "datetime", Noon), patch.object(
            t.sqlite3, "connect", side_effect=[sqlite3.OperationalError("locked"), conn]
        ) as connect:
            with self.assertLogs(t.logger, level="ERROR") as logs:
                await t.TasksCog.sync_roles_loop.coro(cog)
            self.assertIn("will retry", logs.output[0])
            await t.TasksCog.sync_roles_loop.coro(cog)
            self.assertEqual(connect.call_count, 2)
        conn.close.assert_called_once()

    async def test_history_configuration_failure_does_not_skip_other_guilds(self):
        cog = SimpleNamespace(
            bot=SimpleNamespace(wait_until_ready=AsyncMock(), guilds=[
                SimpleNamespace(id=1), SimpleNamespace(id=2)
            ]),
            get_wom_group=AsyncMock(),
        )
        conn = MagicMock()
        conn.execute.return_value.fetchone.return_value = None
        with patch.object(t.sqlite3, "connect", side_effect=[
            sqlite3.OperationalError("locked"), conn
        ]) as connect:
            with self.assertLogs(t.logger, level="ERROR") as logs:
                await t.TasksCog.history_backfill_loop.coro(cog)
            self.assertIn("will retry guild=1", logs.output[0])
            self.assertEqual(connect.call_count, 2)
        conn.close.assert_called_once()
        cog.get_wom_group.assert_not_awaited()
