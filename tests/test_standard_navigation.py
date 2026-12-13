import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import discord
from cogs.native_ticket_cog import (StandardInfoView, STANDARD_OPTIONS, STANDARD_SELECT_ID,
    STANDARD_LEGACY_CONTROLS, NativeTicketCog, GUILD_ID)


class StandardNavigationTests(unittest.IsolatedAsyncioTestCase):
    async def test_persistent_single_select_dispatches_existing_info(self):
        view=StandardInfoView(NS())
        self.assertTrue(view.is_persistent())
        self.assertEqual(len(view.children),1)
        menu=view.children[0]
        self.assertEqual(menu.custom_id,STANDARD_SELECT_ID)
        self.assertEqual(menu.placeholder,"Explore Novus")
        self.assertEqual([(x.value,x.label) for x in menu.options],list(STANDARD_OPTIONS))
        view.show_info=AsyncMock()
        for value,_ in STANDARD_OPTIONS:
            interaction=NS(data={"values":[value]},response=NS(send_message=AsyncMock()))
            await menu.callback(interaction)
            view.show_info.assert_awaited_with(interaction,value)
        for values in ([],["unknown"],["ranks","diary"]):
            interaction=NS(data={"values":values},response=NS(send_message=AsyncMock()))
            await menu.callback(interaction)
            interaction.response.send_message.assert_awaited_once()
        self.assertEqual(view.show_info.await_count,4)

    async def test_migration_edits_once_and_retains_message(self):
        embed=discord.Embed(title="✦ NOVUS | The Standard",description="Original text")
        def rows(ids):
            return [NS(children=[NS(custom_id=x) for x in ids])]
        message=NS(id=200,author=NS(id=77),webhook_id=None,embeds=[embed],
                   components=rows(STANDARD_LEGACY_CONTROLS))
        async def edit(**kwargs):
            self.assertEqual(kwargs["allowed_mentions"].to_dict(),{"parse":[]})
            message.components=rows([kwargs["view"].children[0].custom_id])
        message.edit=AsyncMock(side_effect=edit)
        async def history(**kwargs):
            yield message
        channel=NS(id=111,history=history,fetch_message=AsyncMock(return_value=message),send=AsyncMock())
        guild=NS(id=GUILD_ID,me=NS(id=77),fetch_channel=AsyncMock(return_value=channel))
        cog=NS(production=True,public_enabled=True,panel_lock=asyncio.Lock(),standard_message_id=None,
               public_panels={"application":(111,300)})
        for roster_id in (None,100):
            result=await NativeTicketCog.publish_native_standard(cog,guild,roster_id)
            self.assertEqual(result,200)
        message.edit.assert_awaited_once()
        channel.send.assert_not_awaited()
        self.assertEqual(cog.standard_message_id,200)
        self.assertEqual(message.embeds[0].description,"Original text")

    async def test_missing_roster_does_not_create_replacement(self):
        async def history(**kwargs):
            for message in ():
                yield message
        channel=NS(id=111,history=history,fetch_message=AsyncMock(),send=AsyncMock())
        guild=NS(id=GUILD_ID,me=NS(id=77),fetch_channel=AsyncMock(return_value=channel))
        cog=NS(production=True,public_enabled=True,panel_lock=asyncio.Lock(),
               standard_message_id=None,public_panels={"application":(111,300)})
        self.assertIsNone(await NativeTicketCog.publish_native_standard(cog,guild,None))
        channel.send.assert_not_awaited()
        channel.fetch_message.assert_not_awaited()
