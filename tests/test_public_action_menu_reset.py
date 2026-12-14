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
        interaction=NS(message=NS(id=123,edit=AsyncMock()))
        await menu.callback(interaction)
        view.choose.assert_awaited_once()
        interaction.message.edit.assert_not_awaited()
