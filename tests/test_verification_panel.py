"""The permanent welcome panel stays compact and keeps its persistent button."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import discord

from cogs.verify_cog import VerifyCog, welcome_panel_embeds, welcome_panel_matches, WELCOME_BANNER_URL
from novus_brand_palette import CHAMPAGNE


def message(embeds, attachments=()):
    return NS(
        id=123, author=NS(id=456), webhook_id=None, content=None,
        embeds=embeds, attachments=list(attachments),
        components=[NS(children=[NS(custom_id="novus:verify:rsn:v1",
                                    style=discord.ButtonStyle.success,
                                    label="Verify Your RSN")])],
        edit=AsyncMock(),
    )


class WelcomePanelTests(unittest.IsolatedAsyncioTestCase):
    def test_compact_copy_and_champagne(self):
        banner, verify, invite = welcome_panel_embeds()
        self.assertEqual(banner.image.url, WELCOME_BANNER_URL)
        self.assertTrue(all(e.colour.value == CHAMPAGNE for e in (banner, verify, invite)))
        self.assertTrue(verify.title.endswith("RSN Verification"))
        self.assertIn("Minor Mohi | Echo Mohi", verify.description)
        self.assertIn("any alts in Novus", verify.description)
        self.assertIn("</rsn:", verify.description)
        self.assertIsNone(verify.image.url)
        self.assertIn("https://discord.gg/novusosrs", invite.description)
        self.assertTrue(welcome_panel_matches(message([banner, verify, invite]), [banner, verify, invite]))

    async def test_update_existing_message_without_repost_and_remove_obsolete_art(self):
        expected = welcome_panel_embeds()
        legacy_image = NS(filename="novus-rsn-verification.png")
        legacy = message([expected[0], discord.Embed(title="Welcome to Novus!"),
                          discord.Embed(title="RSN Verification").set_image(url="https://example.com/old.png"),
                          expected[2]], [legacy_image])
        updated = message(expected)
        channel = NS(fetch_message=AsyncMock(side_effect=[legacy, updated]), send=AsyncMock())
        cog = VerifyCog(NS(user=NS(id=456)))
        await cog.migrate_welcome_panel(channel, legacy)
        legacy.edit.assert_awaited_once()
        self.assertEqual(legacy.edit.await_args.kwargs["attachments"], [])
        self.assertEqual(len(legacy.edit.await_args.kwargs["embeds"]), 3)
        channel.send.assert_not_called()
        self.assertEqual([call.args for call in channel.fetch_message.await_args_list], [(123,), (123,)])

    async def test_current_panel_is_not_rewritten_on_reconnect(self):
        fresh = message(welcome_panel_embeds())
        cog = VerifyCog(NS(user=NS(id=456)))
        await cog.migrate_welcome_panel(NS(fetch_message=AsyncMock(return_value=fresh)), fresh)
        fresh.edit.assert_not_called()

    async def test_foreign_message_is_never_edited(self):
        foreign = message(welcome_panel_embeds())
        foreign.author.id = 999
        cog = VerifyCog(NS(user=NS(id=456)))
        with self.assertRaises(ValueError):
            await cog.migrate_welcome_panel(NS(fetch_message=AsyncMock(return_value=foreign)), foreign)
        foreign.edit.assert_not_called()
