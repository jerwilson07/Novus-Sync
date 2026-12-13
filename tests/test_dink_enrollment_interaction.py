import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from dink_enrollment_interaction import enroll
from dink_enrollment_protocol import verify
from dink_feed_registry import GUILD_ID, GROUP_ID
from novus_roles import ROLE_IDS

class EnrollmentInteractionTests(unittest.IsolatedAsyncioTestCase):
    def setup_case(self):
        member=NS(id=42,bot=False,roles=[NS(id=ROLE_IDS["member"])])
        guild=NS(id=GUILD_ID,chunked=True,get_member=lambda owner: member if owner==42 else None)
        interaction=NS(user=member,guild=guild,guild_id=GUILD_ID,
            response=NS(send_message=AsyncMock(),defer=AsyncMock()),
            followup=NS(send=AsyncMock()))
        group={"id":GROUP_ID,"memberships":[{"player":{"id":1,"username":"Vecs"}}]}
        evidence=AsyncMock(return_value=(group,[(42,"Vecs",1)],[],int(time.time())))
        async def redeem(raw,sig,*,actor_id):
            self.assertEqual(verify(b"x"*32,raw,sig,actor_id=actor_id)["wom_id"],1)
            return {"webhook_url":"https://example.com/dink?token="+ "x"*43}
        return interaction,evidence,AsyncMock(side_effect=redeem)

    async def test_private_enrollment_and_pilot_gate(self):
        interaction,evidence,redeem=self.setup_case()
        kwargs=dict(account="Vecs",rotate=False,pilot_users={42},load_evidence=evidence,redeem=redeem,key=b"x"*32)
        with patch("dink_feed_registry.has_verifiable_wom_roster",return_value=True):
            self.assertTrue(await enroll(interaction,**kwargs))
        interaction.response.defer.assert_awaited_once_with(ephemeral=True,thinking=True)
        interaction.followup.send.assert_awaited_once()
        self.assertTrue(interaction.followup.send.call_args.kwargs["ephemeral"])
        self.assertTrue(interaction.followup.send.call_args.kwargs["suppress_embeds"])
        self.assertIn("https://example.com/dink?token=",interaction.followup.send.call_args.args[0])
        interaction,evidence,redeem=self.setup_case()
        kwargs.update(pilot_users=set(),load_evidence=evidence,redeem=redeem)
        self.assertFalse(await enroll(interaction,**kwargs))
        evidence.assert_not_awaited()
        redeem.assert_not_awaited()

    async def test_failure_never_discloses_secret(self):
        interaction,evidence,redeem=self.setup_case()
        redeem.side_effect=ValueError("secret-token-do-not-log")
        with patch("dink_feed_registry.has_verifiable_wom_roster",return_value=True), self.assertLogs("dink_enrollment_interaction",level="WARNING") as logs:
            self.assertFalse(await enroll(interaction,account="Vecs",rotate=False,pilot_users={42},
                 load_evidence=evidence,redeem=redeem,key=b"x"*32))
        self.assertNotIn("secret-token-do-not-log",str(logs.output))
        self.assertNotIn("secret-token-do-not-log",str(interaction.followup.send.call_args))
