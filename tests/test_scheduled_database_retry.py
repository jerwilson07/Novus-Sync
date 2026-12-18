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


class RejoinRoleRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_verified_readback_required_before_receipt(self):
        from tenure_history import initialize_tenure_tables, REJOIN_POLICY_EFFECTIVE
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        c=db.cursor()
        initialize_tenure_tables(c)
        c.execute("CREATE TABLE links(guild_id INTEGER,discord_id INTEGER,wom_id INTEGER)")
        c.execute("CREATE TABLE alt_links(guild_id INTEGER,discord_id INTEGER,wom_id INTEGER)")
        gid=t.NOVUS_GUILD_ID
        left=REJOIN_POLICY_EFFECTIVE
        joined=left+datetime.timedelta(hours=3)
        c.execute("INSERT INTO links VALUES (?,?,?)",(gid,100,11))
        c.execute("INSERT INTO tenure_gap_resets VALUES (?,?,?,?,?)",(gid,25802,11,joined.isoformat(),left.isoformat()))
        desired=SimpleNamespace(id=next(iter(t.TENURE_IDS)))
        before=SimpleNamespace(roles=[])
        after=SimpleNamespace(roles=[desired])
        guild=SimpleNamespace(id=gid,fetch_member=AsyncMock(side_effect=[before,before,before,after]))
        cog=SimpleNamespace(sync_one_member=AsyncMock(return_value={"status":"success","expected_tenure_role":desired,
                "missing_alts":[],"tenure_status":"reset_rank"}))
        group={"id":25802,"memberships":[{"player":{"id":11}}]}
        with patch.object(t,"has_verifiable_wom_roster",return_value=True), patch.object(
                t,"has_novus_member_role",return_value=True),patch.object(t,"has_non_clan_role",return_value=False):
            await t.TasksCog.reconcile_pending_rejoin_roles(cog,c,guild,group)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM tenure_reset_role_receipts").fetchone()[0],0)
            await t.TasksCog.reconcile_pending_rejoin_roles(cog,c,guild,group)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM tenure_reset_role_receipts").fetchone()[0],1)
            await t.TasksCog.reconcile_pending_rejoin_roles(cog,c,guild,group)
        self.assertEqual(cog.sync_one_member.await_count,2)
        self.assertTrue(cog.sync_one_member.await_args.kwargs["tenure_only"])
