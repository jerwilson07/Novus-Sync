import unittest
from types import SimpleNamespace
import discord
from cogs.ticket_access_cog import (
    participant_overwrite, PARTICIPANT_ALLOW, PARTICIPANT_DENY,
    STAFF_IDS, is_staff, TicketAccessCog, TICKET_CATEGORY_IDS,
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
