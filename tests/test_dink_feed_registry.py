import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
from dink_feed_registry import build_feed_snapshot, GUILD_ID, GROUP_ID
from novus_roles import ROLE_IDS

class FeedRegistryTests(unittest.TestCase):
    def test_only_current_linked_members_and_trials(self):
        group = {"id": GROUP_ID, "memberships": [
            {"player": {"id": i, "username": n}} for i, n in
            [(1,"Renamed"),(2,"Clan Alt"),(3,"Trial"),(4,"Former"),(5,"Friend"),(6,"Unlinked"),(7,"Former Alt")]]}
        def member(*roles):
            return NS(bot=False, roles=[NS(id=ROLE_IDS[r]) for r in roles])
        members = {10:member("member"),20:member("trial member"),40:member("verified"),
                   50:member("member","clan friend")}
        guild = NS(id=GUILD_ID,chunked=True,get_member=members.get)
        primary = [(10,"Old name",1),(20,"Trial",3),(40,"Former",4),(50,"Friend",5)]
        alts = [(10,"Clan Alt",2),(40,"Former Alt",7)]
        with patch("dink_feed_registry.has_verifiable_wom_roster",return_value=True):
            snapshot=build_feed_snapshot(group,primary,alts,guild,now=1000)
            self.assertEqual(snapshot["accounts"],[
                {"rsn":"renamed","wom_id":1},{"rsn":"clan alt","wom_id":2},{"rsn":"trial","wom_id":3}])
            self.assertNotIn("discord_id",str(snapshot))
            # An active Discord member who leaves WOM loses primary AND alt access.
            group["memberships"]=[m for m in group["memberships"] if m["player"]["id"]!=1]
            self.assertEqual(build_feed_snapshot(group,primary,alts,guild)["accounts"],[{"rsn":"trial","wom_id":3}])
            guild.chunked=False
            with self.assertRaises(ValueError):
                build_feed_snapshot(group,primary,alts,guild)
    def test_incomplete_roster_fails_closed(self):
        guild=NS(id=GUILD_ID,chunked=True)
        with patch("dink_feed_registry.has_verifiable_wom_roster",return_value=False):
            with self.assertRaises(ValueError):
                build_feed_snapshot({},[],[],guild)
