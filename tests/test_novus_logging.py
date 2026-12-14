import asyncio
import json
import logging
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from discord import app_commands
from novus_logging import RailwayFormatter, report_interaction_error, start_logged_task


import discord
from novus_logging import NovusNoticeModal, notice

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

    def test_wom_verification_credential_is_redacted(self):
        row = logging.LogRecord("novus.test", logging.ERROR, __file__, 1,
                                "Request failed: synthetic-wom-verification-code", (), None)
        with patch.dict(os.environ, {"WOM_GROUP_VERIFICATION_CODE": "synthetic-wom-verification-code"}):
            message = json.loads(RailwayFormatter("test").format(row))["message"]
        self.assertEqual(message, "Request failed: [redacted]")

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
        from novus_logging import check, replace_status_marks, STATUS_X, STATUS_WARNING, STATUS_INCOMPLETE, STATUS_PENDING
        self.assertEqual(check(), "<a:neoncheck:1575270636455076010>")
        self.assertEqual(STATUS_X, "❌")
        self.assertEqual(STATUS_WARNING, "🟡")
        self.assertEqual(STATUS_INCOMPLETE, "✖️")
        self.assertEqual(STATUS_PENDING, "⏳")
        canonical = "<a:neoncheck:1575270636455076010> ✖️ 🟡"
        self.assertEqual(replace_status_marks("✅ ✖️ :warning:"), canonical)
        self.assertEqual(replace_status_marks(canonical), canonical)
        self.assertEqual(replace_status_marks("✖️ ❌ ⚠️ :hourglass_flowing_sand:"), "✖️ ❌ 🟡 ⏳")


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
        self.assertEqual(children[0]["content"],check()+" Complete ✖️ Closed")
        self.assertEqual(children[1]["components"][0]["custom_id"],"legacy✅")
        self.assertEqual(children[1]["components"][0]["emoji"]["id"],"1575270636455076010")
        self.assertEqual(children[1]["components"][1],original["components"][0]["components"][1]["components"][1])
        self.assertEqual(children[2],original["components"][0]["components"][2])
        self.assertEqual(status_history_parts(revised),revised)
        self.assertEqual(original["components"][0]["components"][0]["content"],"✅ Complete ✖️ Closed")


class NoticeDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def interaction(self, kind, *, is_staff=False):
        roles = [SimpleNamespace(id=1532830356875513906)] if is_staff else []
        return SimpleNamespace(
            guild_id=1532817291048124466,
            guild=SimpleNamespace(owner_id=99),
            type=kind,
            user=SimpleNamespace(id=7, roles=roles),
            response=SimpleNamespace(
                is_done=lambda: False,
                send_message=AsyncMock(),
                send_modal=AsyncMock(),
            ),
        )

    def assert_notice_modal(self, interaction, text):
        interaction.response.send_modal.assert_awaited_once()
        modal = interaction.response.send_modal.await_args.args[0]
        self.assertIsInstance(modal, NovusNoticeModal)
        self.assertEqual(modal.children[0].content, text)
        interaction.response.send_message.assert_not_awaited()

    async def test_member_slash_command_uses_notice_modal(self):
        interaction = self.interaction(discord.InteractionType.application_command)
        await notice(interaction, False, "Group details saved.", ephemeral=True)
        self.assert_notice_modal(interaction, "Group details saved.")

    async def test_brief_staff_slash_command_uses_temporary_private_message(self):
        interaction = self.interaction(discord.InteractionType.application_command, is_staff=True)
        await notice(interaction, False, "Group details saved.", ephemeral=True)
        interaction.response.send_modal.assert_not_awaited()
        interaction.response.send_message.assert_awaited_once_with(
            "Group details saved.", ephemeral=True, delete_after=10
        )

    async def test_detailed_staff_slash_command_uses_notice_modal(self):
        interaction = self.interaction(discord.InteractionType.application_command, is_staff=True)
        text = "Group details saved. " + "Details. " * 34
        self.assertGreater(len(text), 300)
        await notice(interaction, False, text, ephemeral=True)
        self.assert_notice_modal(interaction, text)

    async def test_brief_staff_component_uses_notice_modal(self):
        interaction = self.interaction(discord.InteractionType.component, is_staff=True)
        await notice(interaction, False, "Group details saved.", ephemeral=True)
        self.assert_notice_modal(interaction, "Group details saved.")

    async def test_modal_submission_falls_back_to_temporary_private_message(self):
        interaction = self.interaction(discord.InteractionType.modal_submit)
        await notice(interaction, False, "Enter a valid world.", ephemeral=True)
        interaction.response.send_modal.assert_not_awaited()
        interaction.response.send_message.assert_awaited_once_with(
            "Enter a valid world.", ephemeral=True, delete_after=10
        )


