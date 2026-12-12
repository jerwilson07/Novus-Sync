import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from cogs import event_subscriptions_cog as e

class EventDefaultsTests(unittest.IsolatedAsyncioTestCase):
    async def test_trial_full_optout_and_restart(self):
        with tempfile.TemporaryDirectory() as root,patch.object(e,"DB",str(Path(root)/"test.db")):
            e.initialize()
            role=SimpleNamespace(id=e.EVENTS_ROLE_ID)
            full=SimpleNamespace(id=e.ROLE_IDS["member"])
            trial=SimpleNamespace(id=e.ROLE_IDS["trial member"])
            guild=SimpleNamespace(id=e.GUILD_ID)
            member=SimpleNamespace(id=123,guild=guild,bot=False,roles=[trial])
            async def add(r,**kwargs):
                member.roles.append(r)
            member.add_roles=AsyncMock(side_effect=add)
            guild.fetch_member=AsyncMock(return_value=member)
            cog=e.EventSubscriptions(SimpleNamespace())
            with patch.object(e,"manageable",return_value=role):
                self.assertEqual(await cog.grant_default(member),"granted")
                member.roles=[full]
                e.record(member.id,"user-disabled")
                self.assertEqual(await e.EventSubscriptions(SimpleNamespace()).grant_default(member),"handled")
                member.add_roles.assert_awaited_once()
                self.assertEqual(e.state(member.id),"user-disabled")
                member.id=456
                self.assertEqual(await cog.grant_default(member),"granted")
                member.id=789
                self.assertEqual(await cog.grant_default(member),"already-enabled")
                member.roles=[]
                self.assertEqual(await cog.grant_default(member),"ineligible")
                member.roles=[full]
                member.bot=True
                self.assertEqual(await cog.grant_default(member),"ineligible")


    async def test_existing_reaction_panel_kept_and_duplicate_removed(self):
        import discord
        role=SimpleNamespace(id=e.EVENTS_ROLE_ID)
        existing=SimpleNamespace(id=123,author=SimpleNamespace(id=88,bot=True),
            embeds=[discord.Embed(title="🎉 Event Notifications",description="React below to stay notified")],
            components=[],reactions=[SimpleNamespace(emoji="🎉")],delete=AsyncMock())
        duplicate=SimpleNamespace(id=e.REDUNDANT_PANEL_ID,author=SimpleNamespace(id=77,bot=True),
            webhook_id=None,embeds=[discord.Embed(title=e.TITLE)],
            components=[SimpleNamespace(children=[SimpleNamespace(custom_id="novus:events:enable"),
                SimpleNamespace(custom_id="novus:events:disable")])],reactions=[],delete=AsyncMock())
        class Channel:
            id=e.ASSIGN_CHANNEL
            guild=SimpleNamespace(id=e.GUILD_ID)
            def permissions_for(self,r):
                return SimpleNamespace(view_channel=True,read_message_history=True)
            async def history(self,**kwargs):
                yield existing
                yield duplicate
            send=AsyncMock()
        channel=Channel()
        response=SimpleNamespace(status=404,reason="Not Found")
        channel.fetch_message=AsyncMock(side_effect=[duplicate,discord.NotFound(response,"Unknown Message")])
        guild=SimpleNamespace(id=e.GUILD_ID,me=object(),get_role=lambda rid:role,
            fetch_channel=AsyncMock(return_value=channel))
        cog=e.EventSubscriptions(SimpleNamespace(user=SimpleNamespace(id=77)))
        with patch.object(e.discord,"TextChannel",Channel):
            self.assertTrue(await cog.ensure_panel(guild))
        duplicate.delete.assert_awaited_once()
        existing.delete.assert_not_awaited()
        channel.send.assert_not_awaited()
