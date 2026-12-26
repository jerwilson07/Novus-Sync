from unittest import TestCase
from unittest.mock import Mock
import discord
from ranking_guide import GUIDE_TOPIC
from ranking_guide_publication import GUIDE_CHANNEL_ID,channel_owned
from novus_channels import GUILD_ID

class GuidePlacementTests(TestCase):
    def test_owned_channel_survives_owner_move(self):
        channel=Mock(spec=discord.TextChannel)
        channel.id=GUIDE_CHANNEL_ID
        channel.guild.id=GUILD_ID
        channel.topic=GUIDE_TOPIC
        for category in (1,2,None):
            channel.category_id=category
            self.assertTrue(channel_owned(channel))
        channel.id+=1
        self.assertFalse(channel_owned(channel))
