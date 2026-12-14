import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock
import discord
from types import SimpleNamespace
from rwt_detection import classify
from cogs.rwt_monitoring_cog import Store, public_channel, test_channel_enabled, AREA51_CHANNEL_ID
from novus_roles import COMMUNITY_CATEGORY_ID, GUILD_ID, MOD_CHAT_ID

class DetectionTests(unittest.TestCase):
    def test_serious(self):
        for text in ("Anyone selling GP?", "Looking to buy 500m",
                     "by any chance someone that has to much gp and willing to sell some ? 😁",
                     "I'll pay you $50 for 100m"):
            with self.subTest(text=text):
                self.assertEqual(classify(text).action,"quarantine")

    def test_ignore(self):
        for text in ("Clearly I bought my Infernal Cape lol","Buying a TBow for 1.5b",
                     "Anyone lending GP for Bingo?", "Discussing Jagex's RWT bans",
                     "Anyone selling gp jk", "Don't buy GP", "I sold my scythe for 1b"):
            with self.subTest(text=text):
                self.assertIsNone(classify(text))

    def test_indirect_paid_gp_requests(self):
        for text in ("anyone got some gp lying around for a price",
                     "anybody have spare gold for a fee?",
                     "someone got gp for a price?",
                     "anyone have GP at a fair price?",
                     "anyone got gp, name your price"):
            with self.subTest(text=text):
                match = classify(text)
                self.assertEqual(match.action, "review")
                self.assertEqual(match.pattern, "indirect_price_request")
                self.assertEqual(classify(text, {"indirect_price_request": 12}).action, "review")
        for text in ("anyone got spare gp for bingo?",
                     "anyone got gp lying around?",
                     "anyone lending GP for a fee?",
                     "anyone got a tbow for a price?",
                     "anyone got gp for a price jk",
                     "I have some gp lying around"):
            with self.subTest(text=text):
                self.assertIsNone(classify(text))

    def test_indirect_disposal_requests(self):
        for text in ("anyone looking to get rid of some gp",
                     "anyone want to offload spare gold?",
                     "anybody getting rid of extra gp?"):
            with self.subTest(text=text):
                match = classify(text)
                self.assertEqual(match.pattern, "indirect_disposal_request")
                self.assertEqual(match.action, "review")
                self.assertEqual(classify(text, {"indirect_disposal_request": 12}).action, "review")
        for text in ("anyone looking to get rid of some gp for free",
                     "anyone looking to get rid of some gp for a giveaway",
                     "I am getting rid of gp",
                     "anyone looking to get rid of a scythe",
                     "anyone looking to get rid of some gp jk"):
            with self.subTest(text=text):
                self.assertIsNone(classify(text))

    def test_ambiguous_and_bounded(self):
        self.assertEqual(classify("How much per mil?",{"rate_question":100}).action,"review")
        self.assertEqual(classify("Anyone selling GP?",{"direct_request":-100}).action,"review")
        self.assertEqual(classify("selling gp",{"currency_trade":100}).action,"review")

    def test_persistent_single_feedback(self):
        with tempfile.TemporaryDirectory() as folder:
            path=str(Path(folder)/"test.sqlite")
            store=Store(path)
            message=SimpleNamespace(id=1,channel=SimpleNamespace(id=2),author=SimpleNamespace(id=3),
                                    content="Anyone selling GP?")
            self.assertTrue(store.insert(message,classify(message.content)))
            self.assertFalse(store.insert(message,classify(message.content)))
            self.assertTrue(store.resolve(1,"dismiss",4))
            self.assertFalse(store.resolve(1,"confirm",5))
            self.assertEqual(Store(path).adjustments(),{"direct_request":-4})
            self.assertEqual(Store(path).get(1)["reviewer_id"],4)


class CommunityScopeTests(unittest.TestCase):
    def channel(self, category=COMMUNITY_CATEGORY_ID, channel_id=123, guild_id=GUILD_ID, kind=discord.TextChannel):
        channel = MagicMock(spec=kind)
        channel.guild.id = guild_id
        channel.id = channel_id
        channel.category_id = category
        return channel

    def test_category_and_exclusions(self):
        self.assertTrue(public_channel(self.channel()))
        self.assertTrue(public_channel(self.channel(channel_id=456)))
        self.assertFalse(public_channel(self.channel(category=999)))
        self.assertFalse(public_channel(self.channel(channel_id=MOD_CHAT_ID)))
        self.assertFalse(public_channel(self.channel(guild_id=999)))
        self.assertFalse(public_channel(None))

    def test_threads(self):
        thread = MagicMock(spec=discord.Thread)
        thread.parent = self.channel()
        thread.type = discord.ChannelType.public_thread
        self.assertTrue(public_channel(thread))
        thread.type = discord.ChannelType.private_thread
        self.assertFalse(public_channel(thread))
        thread.type = discord.ChannelType.public_thread
        thread.parent = self.channel(category=999)
        self.assertFalse(public_channel(thread))

    def test_forum_and_voice_text_scope(self):
        for kind in (discord.ForumChannel, discord.VoiceChannel, discord.StageChannel):
            self.assertTrue(public_channel(self.channel(kind=kind)))
            self.assertFalse(public_channel(self.channel(category=999,kind=kind)))

    def test_area51_opt_in(self):
        test = self.channel(category=999, channel_id=AREA51_CHANNEL_ID)
        self.assertTrue(test_channel_enabled(test,True))
        self.assertFalse(test_channel_enabled(test,False))
        self.assertFalse(test_channel_enabled(self.channel(),True))
        self.assertFalse(test_channel_enabled(self.channel(channel_id=AREA51_CHANNEL_ID,guild_id=999),True))
