"""Preserve original gear files when editing a submitted application."""
import io
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from cogs.application_cog import ApplicationCog, application_layout_key


def attachment(i):
    name=f"gear-123-{i}.png"
    url=f"https://cdn.discordapp.com/attachments/1/{i}/{name}"
    return SimpleNamespace(filename=name,url=url,to_file=AsyncMock(
        side_effect=lambda **kwargs: discord.File(io.BytesIO(b"original-proof"),filename=kwargs["filename"])))


class GearDisplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_existing_four_attachments_reuploaded_into_embeds(self):
        cog=ApplicationCog.__new__(ApplicationCog)
        attachments=[attachment(i) for i in range(1,5)]
        cards=[discord.Embed(title="Application")]
        for a in attachments:
            card=discord.Embed(title="Gear")
            card.set_image(url=a.url)
            cards.append(card)
        async def edit(**kwargs):
            self.assertEqual(len(kwargs["attachments"]),4)
            for card,file,a in zip(kwargs["embeds"][1:],kwargs["attachments"],attachments):
                self.assertIsInstance(file,discord.File)
                self.assertEqual(file.filename,a.filename)
                self.assertEqual(card.image.url,f"attachment://{a.filename}")
                self.assertEqual(file.fp.read(),b"original-proof")
            self.assertEqual(kwargs["allowed_mentions"].to_dict(),{"parse":[]})
        msg=SimpleNamespace(attachments=attachments,edit=AsyncMock(side_effect=edit))
        await cog.edit_preserving_gear(msg,cards)
        msg.edit.assert_awaited_once()
        for a in attachments:
            a.to_file.assert_awaited_once_with(filename=a.filename)
        self.assertEqual(cards[1].image.url,attachments[0].url)

    async def test_unmatched_evidence_is_never_replaced(self):
        cog=ApplicationCog.__new__(ApplicationCog)
        attachments=[attachment(1),attachment(2)]
        card=discord.Embed(title="Gear")
        card.set_image(url=attachments[0].url)
        msg=SimpleNamespace(attachments=attachments,edit=AsyncMock())
        with self.assertRaises(RuntimeError):
            await cog.edit_preserving_gear(msg,[card])
        msg.edit.assert_not_awaited()
        for a in attachments:
            a.to_file.assert_not_awaited()

    async def test_download_failure_never_edits_original_message(self):
        cog=ApplicationCog.__new__(ApplicationCog)
        attachments=[attachment(1),attachment(2)]
        attachments[1].to_file.side_effect=RuntimeError("download failed")
        cards=[]
        for a in attachments:
            card=discord.Embed(title="Gear")
            card.set_image(url=a.url)
            cards.append(card)
        msg=SimpleNamespace(attachments=attachments,edit=AsyncMock())
        with self.assertRaises(RuntimeError):
            await cog.edit_preserving_gear(msg,cards)
        msg.edit.assert_not_awaited()

    def test_rotating_discord_metadata_does_not_trigger_gear_reupload(self):
        original = discord.Embed(title="Gear")
        original.set_image(url="https://cdn.discordapp.com/attachments/1/2/gear-123-1.png?ex=abc")
        updated = discord.Embed.from_dict({
            "title": "Gear",
            "image": {"url": "https://media.discordapp.net/attachments/1/2/gear-123-1.png?ex=def",
                      "proxy_url": "https://media.discordapp.net/proxy", "width": 100, "height": 100},
        })
        self.assertEqual(application_layout_key(original), application_layout_key(updated))
        updated.set_image(url="https://cdn.discordapp.com/attachments/1/3/gear-123-2.png")
        self.assertNotEqual(application_layout_key(original), application_layout_key(updated))
