"""The two staff commands delegate to the same reconciliation pipeline."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from cogs.config_cog import ConfigCog, COUNCIL_ROLE_ID
from cogs.tasks_cog import TasksCog
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch

class CombinedCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_autolink_delegates_to_canonical_reconciliation(self):
        run=AsyncMock()
        cog=ConfigCog.__new__(ConfigCog)
        cog.bot=NS(get_cog=lambda name:NS(run_full_sync=run))
        interaction=NS(user=NS(roles=[NS(id=COUNCIL_ROLE_ID)]))
        await ConfigCog.autolink.callback(cog,interaction)
        run.assert_awaited_once_with(interaction)

    async def test_syncall_compatibility_alias(self):
        cog=TasksCog.__new__(TasksCog)
        cog.run_full_sync=AsyncMock()
        interaction=NS()
        await TasksCog.syncall.callback(cog,interaction)
        cog.run_full_sync.assert_awaited_once_with(interaction)

    async def test_shared_pipeline_links_before_role_sync_and_holds_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"wom_multi.db"
            connect=sqlite3.connect
            with connect(path) as db:
                db.execute("CREATE TABLE guild_configs(guild_id INTEGER,group_id INTEGER)")
                db.execute("INSERT INTO guild_configs VALUES(1,123)")
            roster={"id":123,"memberCount":1,"memberships":[{"player":{"id":100,"username":"Fixture"}}]}
            cog=TasksCog.__new__(TasksCog)
            cog.get_wom_group=AsyncMock(return_value=(roster,200))
            order=[]
            async def link(guild,data):
                self.assertIs(data,roster)
                order.append("links")
                return {"error":"fixture"}
            auto=NS(run_autolink_for_guild=AsyncMock(side_effect=link))
            cog.bot=NS(get_cog=lambda name:auto)
            cog.prepare_tenure_history=AsyncMock()
            guild=NS(id=1,chunked=True)
            with patch("cogs.tasks_cog.sqlite3.connect",side_effect=lambda _:connect(path)), \
                 patch("cogs.tasks_cog.notice",new=AsyncMock()):
                await cog._run_full_sync(NS(),guild)
                cog.prepare_tenure_history.assert_not_awaited()
                self.assertEqual(order,["links"])
                async def prepare(cursor,guild,data):
                    self.assertIs(data,roster)
                    order.append("tenure")
                    raise RuntimeError("fixture: stop after sequence check")
                auto.run_autolink_for_guild.side_effect=None
                auto.run_autolink_for_guild.return_value={}
                cog.prepare_tenure_history.side_effect=prepare
                with self.assertRaisesRegex(RuntimeError,"fixture"):
                    await cog._run_full_sync(NS(),guild)
                self.assertEqual(order,["links","tenure"])
                self.assertEqual(cog.get_wom_group.await_count,2)
