import unittest
from types import SimpleNamespace
from event_mentions import event_announcement_mentions, GUILD_ID, EVENTS_CHANNEL_ID, EVENTS_ROLE_ID

class EventMentionsTests(unittest.TestCase):
    def test_only_events_role(self):
        role=SimpleNamespace(id=EVENTS_ROLE_ID,mention=f"<@&{EVENTS_ROLE_ID}>",mentionable=False)
        guild=SimpleNamespace(id=GUILD_ID,me=object(),get_role=lambda rid:role if rid==EVENTS_ROLE_ID else None)
        channel=SimpleNamespace(id=EVENTS_CHANNEL_ID,guild=guild,permissions_for=lambda m:SimpleNamespace(mention_everyone=True))
        kwargs=event_announcement_mentions(guild,channel)
        self.assertEqual(kwargs["content"],role.mention)
        self.assertEqual(kwargs["allowed_mentions"].to_dict(),{"roles":[EVENTS_ROLE_ID],"parse":[]})
        channel.permissions_for=lambda m:SimpleNamespace(mention_everyone=False)
        self.assertIsNone(event_announcement_mentions(guild,channel)["content"])
        channel.id=123
        with self.assertRaises(ValueError):
            event_announcement_mentions(guild,channel)
