import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

from cogs.native_ticket_cog import PanelView


class PublicActionMenuResetTests(unittest.IsolatedAsyncioTestCase):
    async def test_ticket_and_academy_menus_reset_after_dispatch(self):
        for panel in ("general", "academy"):
            cog=NS(authorized=Mock(return_value=True))
            view=PanelView(cog,panel)
            menu=view.children[0]
            kind=menu.options[0].value
            menu._values=[kind]
            events=[]
            async def choose(interaction,value):
                self.assertEqual(value,kind)
                events.append("action")
            async def edit(**kwargs):
                events.append("reset")
                fresh=kwargs["view"].children[0]
                self.assertEqual(fresh.custom_id,menu.custom_id)
                self.assertEqual(fresh.placeholder,menu.placeholder)
                self.assertFalse(any(option.default for option in fresh.options))
            view.choose=AsyncMock(side_effect=choose)
            interaction=NS(message=NS(id=123,edit=AsyncMock(side_effect=edit)))
            await menu.callback(interaction)
            self.assertEqual(events,["action","reset"])

    async def test_unauthorized_action_does_not_edit_panel(self):
        cog=NS(authorized=Mock(return_value=False))
        view=PanelView(cog,"general")
        menu=view.children[0]
        menu._values=[menu.options[0].value]
        view.choose=AsyncMock()
        interaction=NS(guild_id=1,message=NS(id=123,edit=AsyncMock()))
        await menu.callback(interaction)
        view.choose.assert_awaited_once()
        interaction.message.edit.assert_not_awaited()

    async def test_denied_member_on_current_bound_academy_menu_resets_privately(self):
        from native_ticket_policy import GUILD_ID, SUPPORT_CHANNEL
        cog=NS(authorized=Mock(return_value=False),public_enabled=True,
               public_panels={"academy":(SUPPORT_CHANNEL,123)},bot=NS(user=NS(id=42)))
        view=PanelView(cog,"academy")
        menu=view.children[0]
        menu._values=[menu.options[0].value]
        message=NS(id=123,author=NS(id=42),webhook_id=None,edit=AsyncMock())
        interaction=NS(guild_id=GUILD_ID,channel_id=SUPPORT_CHANNEL,message=message,
                       response=NS(send_message=AsyncMock()))
        await menu.callback(interaction)
        interaction.response.send_message.assert_awaited_once_with("This option is reserved for full Novus members.",ephemeral=True)
        message.edit.assert_awaited_once()
        fresh=message.edit.call_args.kwargs["view"].children[0]
        self.assertFalse(any(option.default for option in fresh.options))
        message.id=124
        message.edit.reset_mock()
        await menu.callback(interaction)
        message.edit.assert_not_awaited()
