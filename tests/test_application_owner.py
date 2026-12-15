import unittest
from cogs.application_cog import choose_application_owner

class ApplicationOwnerTests(unittest.TestCase):
    def test_existing_applicant_survives_invitation(self):
        self.assertEqual(choose_application_owner([1,2],saved_id=1,topic_id=1),1)
        self.assertIsNone(choose_application_owner([2],saved_id=1))
        self.assertIsNone(choose_application_owner([1,2],saved_id=1,topic_id=2))

    def test_new_ticket_requires_unambiguous_owner(self):
        self.assertEqual(choose_application_owner([1]),1)
        self.assertIsNone(choose_application_owner([1,2]))
        self.assertIsNone(choose_application_owner([1,2],topic_id=1))
        self.assertEqual(choose_application_owner([1,2],topic_id=1,trusted_opening=True),1)
        self.assertIsNone(choose_application_owner([1,2],topic_id=3,trusted_opening=True))


class MissingApplicantTests(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_member_is_not_a_recovery_failure(self):
        import discord
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock
        from cogs.application_cog import ApplicationCog,TEST_CHANNEL
        missing=discord.NotFound(NS(status=404,reason="Not Found"),{"code":10007,"message":"Unknown Member"})
        fetch=AsyncMock(side_effect=missing)
        channel=NS(id=TEST_CHANNEL+1,guild=NS(fetch_member=fetch))
        cog=NS(graduation_evidence=AsyncMock())
        self.assertIsNone(await ApplicationCog.trial_context(cog,channel,123))
        cog.graduation_evidence.assert_not_awaited()
        # The next lookup is still performed; a rejoining member is not blacklisted.
        self.assertIsNone(await ApplicationCog.trial_context(cog,channel,123))
        self.assertEqual(fetch.await_count,2)

    async def test_other_discord_errors_still_propagate(self):
        import discord
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock
        from cogs.application_cog import ApplicationCog,TEST_CHANNEL
        unknown=discord.NotFound(NS(status=404,reason="Not Found"),{"code":10003,"message":"Unknown Channel"})
        channel=NS(id=TEST_CHANNEL+1,guild=NS(fetch_member=AsyncMock(side_effect=unknown)))
        with self.assertRaises(discord.NotFound):
            await ApplicationCog.trial_context(NS(),channel,123)
