import unittest
from types import SimpleNamespace
import discord
from cogs.ticket_access_cog import (
    participant_overwrite, PARTICIPANT_ALLOW, PARTICIPANT_DENY,
    STAFF_IDS, is_staff, TicketAccessCog, TICKET_CATEGORY_IDS, MEE6_ID, ticket_open_state, ticket_controls,
)

class TicketAccessTests(unittest.TestCase):
    def test_add_grants_required_permissions(self):
        overwrite = participant_overwrite(discord.PermissionOverwrite(), True)
        for name in PARTICIPANT_ALLOW:
            self.assertIs(getattr(overwrite, name), True)
        for name in PARTICIPANT_DENY:
            self.assertIs(getattr(overwrite, name), False)

    def test_remove_blocks_view_and_preserves_unrelated_overwrite(self):
        overwrite = discord.PermissionOverwrite(speak=False)
        participant_overwrite(overwrite, True)
        participant_overwrite(overwrite, False)
        self.assertIs(overwrite.view_channel, False)
        self.assertIsNone(overwrite.send_messages)
        self.assertIs(overwrite.speak, False)

    def test_staff_and_category_scope(self):
        self.assertTrue(is_staff(SimpleNamespace(roles=[SimpleNamespace(id=next(iter(STAFF_IDS)))])))
        self.assertFalse(is_staff(SimpleNamespace(roles=[SimpleNamespace(id=1)])))
        self.assertIn(1532957347507601419, TICKET_CATEGORY_IDS)
        self.assertEqual({c.name for c in TicketAccessCog.ticket.commands}, {"add", "remove"})

    def test_decorated_ticket_controls(self):
        def message(close_disabled=False,reopen_disabled=True,author=MEE6_ID):
            return SimpleNamespace(author=SimpleNamespace(id=author,bot=True),
                components=[SimpleNamespace(children=[
                    SimpleNamespace(label="🔒 Close",disabled=close_disabled),
                    SimpleNamespace(label="🔓 Reopen",disabled=reopen_disabled),
                    SimpleNamespace(label="🗑️ Delete",disabled=False)])])
        self.assertTrue(ticket_open_state(message()))
        self.assertFalse(ticket_open_state(message(close_disabled=True,reopen_disabled=False)))
        self.assertFalse(ticket_open_state(message(reopen_disabled=False)))
        self.assertFalse(ticket_open_state(message(author=1)))
        self.assertEqual(set(ticket_controls(message())),{"close","reopen","delete"})
