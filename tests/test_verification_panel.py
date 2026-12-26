"""The permanent welcome panel stays compact and keeps its persistent button."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

from cogs.verify_cog import VerifyCog, VerifyModal, VerifyView, NOVUS_GUILD_ID, welcome_panel_embeds, welcome_panel_matches, WELCOME_BANNER_URL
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

    async def test_restore_original_image_in_place(self):
        expected = welcome_panel_embeds()
        legacy = message(expected)
        url = "https://cdn.discordapp.com/attachments/1/2/novus-rsn-verification.png"
        updated = message(welcome_panel_embeds(url), [NS(filename="novus-rsn-verification.png", url=url)])
        channel = NS(fetch_message=AsyncMock(side_effect=[legacy, updated]), send=AsyncMock())
        cog = VerifyCog(NS(user=NS(id=456)))
        with patch("cogs.verify_cog.original_chatbox_artwork", new=AsyncMock(return_value=(b"original image", "novus-rsn-verification.png"))):
            await cog.migrate_welcome_panel(channel, legacy)
        legacy.edit.assert_awaited_once()
        self.assertEqual(legacy.edit.await_args.kwargs["attachments"][0].filename, "novus-rsn-verification.png")
        self.assertEqual(legacy.edit.await_args.kwargs["embeds"][1].image.url, "attachment://novus-rsn-verification.png")
        channel.send.assert_not_called()

    async def test_current_panel_is_not_rewritten_on_reconnect(self):
        url = "https://cdn.discordapp.com/attachments/1/2/novus-rsn-verification.png"
        fresh = message(welcome_panel_embeds(url), [NS(filename="novus-rsn-verification.png", url=url)])
        cog = VerifyCog(NS(user=NS(id=456)))
        await cog.migrate_welcome_panel(NS(fetch_message=AsyncMock(return_value=fresh)), fresh)
        fresh.edit.assert_not_called()

    async def test_missing_legacy_art_preserves_existing_panel(self):
        fresh = message(welcome_panel_embeds())
        cog = VerifyCog(NS(user=NS(id=456)))
        with patch("cogs.verify_cog.original_chatbox_artwork", new=AsyncMock(side_effect=ValueError("Missing image"))):
            await cog.migrate_welcome_panel(NS(fetch_message=AsyncMock(return_value=fresh)), fresh)
        fresh.edit.assert_not_called()

    async def test_foreign_message_is_never_edited(self):
        foreign = message(welcome_panel_embeds())
        foreign.author.id = 999
        cog = VerifyCog(NS(user=NS(id=456)))
        with self.assertRaises(ValueError):
            await cog.migrate_welcome_panel(NS(fetch_message=AsyncMock(return_value=foreign)), foreign)
        foreign.edit.assert_not_called()


class VerificationEntryPointTests(unittest.IsolatedAsyncioTestCase):
    async def test_slash_and_green_button_share_verification(self):
        cog = NS(verify_rsn=AsyncMock())
        interaction = NS(guild_id=NOVUS_GUILD_ID, response=NS(send_modal=AsyncMock()))
        await VerifyCog.rsn.callback(cog, interaction, "Fixture")
        cog.verify_rsn.assert_awaited_once_with(interaction, "Fixture")
        cog.verify_rsn.reset_mock()
        view = VerifyView(cog)
        button = view.children[0]
        self.assertEqual(button.custom_id, "novus:verify:rsn:v1")
        self.assertEqual(button.style, discord.ButtonStyle.success)
        await button.callback(interaction)
        modal = interaction.response.send_modal.await_args.args[0]
        self.assertIsInstance(modal, VerifyModal)
        self.assertIs(modal.cog, cog)
        await VerifyModal.on_submit(NS(cog=modal.cog, username=NS(value="Fixture")), interaction)
        cog.verify_rsn.assert_awaited_once_with(interaction, "Fixture")
