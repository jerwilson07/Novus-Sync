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
