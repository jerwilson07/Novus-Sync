import unittest
from types import SimpleNamespace as Obj
from cogs.ticket_access_cog import ticket_open_state,ticket_idle_guidance,MEE6_ID

class TicketIdleTests(unittest.TestCase):
    def test_closed_or_untrusted_opening_is_rejected(self):
        def message(disabled=False,author=MEE6_ID):
            return Obj(author=Obj(id=author,bot=True),components=[Obj(children=[
                Obj(label="Close",disabled=disabled),Obj(label="Delete",disabled=False)])])
        self.assertTrue(ticket_open_state(message()))
        self.assertFalse(ticket_open_state(message(True)))
        self.assertFalse(ticket_open_state(message(author=1532817291048124467)))
    def test_guidance_is_specific(self):
        self.assertIn("/diary",ticket_idle_guidance(1560643971623944203,""))
        self.assertIn("availability",ticket_idle_guidance(1560642906518331402,"tob"))
        self.assertIn("evidence",ticket_idle_guidance(1532957347507601419,"report"))
        self.assertNotIn("/diary",ticket_idle_guidance(1532957347507601419,"support"))


class NativeIdleOwnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_persisted_public_owner_required(self):
        from unittest.mock import Mock, AsyncMock
        from cogs.ticket_access_cog import TicketAccessCog
        from native_ticket_policy import TYPES, GUILD_ID
        owner=Obj(id=1532817291048124467)
        channel=Obj(id=456,topic="Novus Ticket | Request Help | Owner: <@1532817291048124467>",guild=Obj(id=GUILD_ID),category_id=TYPES["support"].category)
        adapter=Obj(production=True,store=Obj(by_channel=Mock(return_value=Obj(kind="support",owner_id=1532817291048124467,state="open",number=1)),is_public_ticket=Mock(return_value=True)),verified_owner=AsyncMock(return_value=owner))
        cog=Obj(bot=Obj(get_cog=lambda name:adapter))
        from native_ticket_policy import TOPIC_LABELS
        channel.topic=f"Novus Ticket | {TOPIC_LABELS['support']} | Owner: <@1532817291048124467>"
        self.assertIs(await TicketAccessCog.native_idle_owner(cog,channel),owner)
        adapter.store.is_public_ticket.return_value=False
        self.assertIsNone(await TicketAccessCog.native_idle_owner(cog,channel))
        adapter.store.is_public_ticket.return_value=True
        adapter.store.by_channel.return_value.state="closed"
        self.assertIsNone(await TicketAccessCog.native_idle_owner(cog,channel))
