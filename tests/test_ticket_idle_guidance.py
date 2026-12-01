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
        self.assertFalse(ticket_open_state(message(author=123)))
    def test_guidance_is_specific(self):
        self.assertIn("/diary",ticket_idle_guidance(1560643971623944203,""))
        self.assertIn("availability",ticket_idle_guidance(1560642906518331402,"tob"))
        self.assertIn("evidence",ticket_idle_guidance(1532957347507601419,"report"))
        self.assertNotIn("/diary",ticket_idle_guidance(1532957347507601419,"support"))
