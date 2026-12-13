import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
from dink_feed_registry import authorize_enrollment, GUILD_ID, GROUP_ID
from dink_enrollment_protocol import verify
from novus_roles import ROLE_IDS

class EnrollmentAuthorizationTests(unittest.TestCase):
    def test_owner_only_fresh_current_accounts(self):
        group = {"id": GROUP_ID, "memberships": [{"player":{"id":1,"username":"Main"}},{"player":{"id":2,"username":"Alt"}},{"player":{"id":3,"username":"Other"}}]}
        member=NS(bot=False,roles=[NS(id=ROLE_IDS["member"])])
        guild=NS(id=GUILD_ID,chunked=True,get_member=lambda owner:member)
        primary=[(10,"Main",1),(20,"Other",3)]
        alts=[(10,"Alt",2)]
        key=b"x"*32
        def authorize(actor=10,wid=2,observed=1000):
            return authorize_enrollment(group,primary,alts,guild,actor_id=actor,wom_id=wid,observed_at=observed,key=key,now=1000)
        with patch("dink_feed_registry.has_verifiable_wom_roster",return_value=True):
            raw,sig=authorize()
            self.assertEqual(verify(key,raw,sig,actor_id=10,now=1000)["wom_id"],2)
            for args in [(20,2,1000),(10,3,1000),(10,2,939),(10,2,1001)]:
                with self.assertRaises(ValueError):
                    authorize(*args)
            group["memberships"].pop(0)
            with self.assertRaises(ValueError):
                authorize()
