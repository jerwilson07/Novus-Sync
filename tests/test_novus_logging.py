import asyncio
import json
import logging
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from discord import app_commands
from novus_logging import RailwayFormatter, report_interaction_error, start_logged_task


class LoggingTests(unittest.IsolatedAsyncioTestCase):
    def test_structured_log_preserves_traceback_and_redacts(self):
        try:
            raise RuntimeError("secret-example https://example.test/proof?signature=hidden")
        except RuntimeError as error:
            row = logging.LogRecord(
                "novus.test", logging.ERROR, __file__, 1, "request failed", (),
                (type(error), error, error.__traceback__),
            )
        with patch.dict(os.environ, {"DISCORD_TOKEN": "secret-example"}):
            line = RailwayFormatter("test").format(row)
        self.assertEqual(len(line.splitlines()), 1)
        data = json.loads(line)
        self.assertEqual(data["level"], "error")
        self.assertEqual(data["service"], "test")
        self.assertIn("Traceback", data["message"])
        self.assertIn("https://example.test/proof?[redacted]", data["message"])
        self.assertNotIn("secret-example", line)
        self.assertNotIn("signature=hidden", line)

    def test_interaction_context_and_expected_denial(self):
        i = SimpleNamespace(id=1, guild_id=2, channel_id=3)
        with self.assertLogs("novus.interactions", level="DEBUG") as captured:
            report_interaction_error(i, app_commands.CheckFailure("denied"), "audit")
            report_interaction_error(i, RuntimeError("unexpected"), "audit")
        self.assertEqual([r.levelname for r in captured.records], ["DEBUG", "ERROR"])
        self.assertIn("interaction_id=1 guild_id=2 channel_id=3", captured.output[1])
        self.assertIn("RuntimeError: unexpected", captured.output[1])

    async def test_background_failure_is_named_and_cancel_is_quiet(self):
        async def fail():
            raise RuntimeError("task stopped")

        with self.assertLogs("novus.tasks", level="ERROR") as captured:
            failure = start_logged_task(fail(), name="example-task")
            cancelled = start_logged_task(asyncio.sleep(60), name="cancelled-task")
            cancelled.cancel()
            await asyncio.gather(failure, cancelled, return_exceptions=True)
        self.assertEqual(len(captured.records), 1)
        self.assertIn("example-task", captured.output[0])
        self.assertIn("RuntimeError: task stopped", captured.output[0])


class BrandingTests(unittest.TestCase):
    def test_title_migration_is_idempotent_and_preserves_body_text(self):
        from novus_logging import branded_title, branded_headings
        self.assertEqual(branded_title("Novus PvM Diary"), "✦ Novus PvM Diary")
        self.assertEqual(branded_title("✦ Novus PvM Diary"), "✦ Novus PvM Diary")
        self.assertEqual(branded_title("✦ NOVUS TOP 10 OVERALL"), "✦ NOVUS OVERALL TOP 10")
        self.assertEqual(branded_title("Novus Trial Vouches"), "✦ Novus Trial Vouches")
        self.assertEqual(branded_headings("## Novus Raider\nJoin Novus Raider today."),
                         "## ✦ Novus Raider\nJoin Novus Raider today.")
        self.assertEqual(branded_title("Novus Membership • Account Verification"),
                         "Novus Membership • Account Verification")


class InteractionRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_deferred_failure_resolves_thinking(self):
        import discord
        from novus_logging import handle_interaction_error
        edit=AsyncMock()
        i=SimpleNamespace(id=1,guild_id=2,channel_id=3,
            response=SimpleNamespace(is_done=lambda:True,type=discord.InteractionResponseType.deferred_channel_message),
            edit_original_response=edit)
        with patch("novus_logging.alert_staff",new=AsyncMock()):
            await handle_interaction_error(i,RuntimeError("test"),"submission")
            await asyncio.sleep(0)
        edit.assert_awaited_once()
        self.assertIn("may have been saved",edit.call_args.kwargs["content"])

    async def test_none_view_is_omitted(self):
        from novus_logging import notice
        send=AsyncMock(return_value=None)
        i=SimpleNamespace(followup=SimpleNamespace(send=send))
        await notice(i,True,"Saved.",ephemeral=True,view=None)
        self.assertNotIn("view",send.call_args.kwargs)

if __name__ == "__main__":
    unittest.main()


class CanonicalStatusTests(unittest.TestCase):
    def test_shared_novus_status_symbols(self):
        from novus_logging import check, replace_status_marks, STATUS_X, STATUS_WARNING
        self.assertEqual(check(), "<a:neoncheck:1575270636455076010>")
        self.assertEqual(STATUS_X, "❌")
        self.assertEqual(STATUS_WARNING, "⚠️")
        canonical = "<a:neoncheck:1575270636455076010> ❌ ⚠️"
        self.assertEqual(replace_status_marks("✅ ✖️ :warning:"), canonical)
        self.assertEqual(replace_status_marks(canonical), canonical)


class HistoricalComponentBrandingTests(unittest.TestCase):
    def test_preserves_component_ids_and_evidence(self):
        from novus_logging import status_history_parts,check
        original={"content":"","embeds":[],"components":[{"type":17,"components":[
            {"type":10,"content":"✅ Complete ✖️ Closed"},
            {"type":1,"components":[{"type":2,"style":2,"custom_id":"legacy✅","label":"Open","emoji":{"id":None,"name":"✅"}},{"type":2,"style":5,"url":"https://example.invalid/✅","label":"Proof"}]},
            {"type":12,"items":[{"media":{"url":"attachment://proof.png"}}]}
        ]}]}
        revised=status_history_parts(original)
        children=revised["components"][0]["components"]
        self.assertEqual(children[0]["content"],check()+" Complete ❌ Closed")
        self.assertEqual(children[1]["components"][0]["custom_id"],"legacy✅")
        self.assertEqual(children[1]["components"][0]["emoji"]["id"],"1575270636455076010")
        self.assertEqual(children[1]["components"][1],original["components"][0]["components"][1]["components"][1])
        self.assertEqual(children[2],original["components"][0]["components"][2])
        self.assertEqual(status_history_parts(revised),revised)
        self.assertEqual(original["components"][0]["components"][0]["content"],"✅ Complete ✖️ Closed")
