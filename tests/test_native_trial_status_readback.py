import unittest
from types import SimpleNamespace
import discord
from cogs.application_cog import ApplicationCog, active_trial_card, applicant_status_embed, public_status_key
from novus_artwork import ARTWORK_URLS


class NativeTrialStatusTests(unittest.TestCase):
    def test_trial_readback_uses_channel_aware_renderer(self):
        cog=object.__new__(ApplicationCog)
        cog.bot=SimpleNamespace(user=SimpleNamespace(display_avatar=SimpleNamespace(url="https://example.com/sync-bot.png")))
        native=SimpleNamespace(topic="novus-native-ticket:application",guild=SimpleNamespace(icon=None))
        legacy=SimpleNamespace(topic=None,guild=SimpleNamespace(icon=None))
        staff=discord.Embed(title="Private",description="**Applicant:** <@123>")
        staff.add_field(name="Application Status",value="Pending",inline=False)
        desired=active_trial_card(staff,{"pathway":"raidtrial"})
        native_card=cog.applicant_card(native,desired,submitted=True)
        legacy_card=applicant_status_embed(desired,submitted=True)
        # Both renderers now intentionally use the same Novus blue.
        self.assertEqual(native_card.color.value,0xD2AA7A)
        self.assertEqual(native_card.thumbnail.url, ARTWORK_URLS["icon"])
        self.assertNotEqual(native_card.thumbnail.url,cog.bot.user.display_avatar.url)
        native.guild.icon=SimpleNamespace(url="https://example.com/novus.png")
        self.assertEqual(cog.applicant_card(native,desired,submitted=True).thumbnail.url,
                         native.guild.icon.url)
        native.guild.icon=None
        self.assertEqual(public_status_key(native_card),public_status_key(legacy_card))
        pending=discord.Embed(title="Private",description="**Applicant:** <@123>")
        self.assertNotEqual(public_status_key(cog.applicant_card(native,pending)),
                            public_status_key(cog.applicant_card(legacy,pending)))
        self.assertEqual(public_status_key(cog.applicant_card(native,desired,submitted=True)),
                         public_status_key(discord.Embed.from_dict(native_card.to_dict())))
        self.assertEqual(public_status_key(cog.applicant_card(legacy,desired,submitted=True)),
                         public_status_key(legacy_card))
        self.assertIn("Trial membership granted",native_card.fields[0].value)
        self.assertNotIn("Pending",native_card.fields[0].value)
