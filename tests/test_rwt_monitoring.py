import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
import discord
from types import SimpleNamespace
from rwt_detection import classify
from cogs.rwt_monitoring_cog import Store, public_channel, test_channel_enabled, AREA51_CHANNEL_ID, RWTMonitoring, ReviewButton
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


class StaffActionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.cog = SimpleNamespace(store=Store(str(Path(self.folder.name)/"rwt.sqlite")))
        self.channel = MagicMock(spec=discord.TextChannel)
        self.channel.id = 44
        self.channel.guild.id = GUILD_ID
        self.channel.category_id = COMMUNITY_CATEGORY_ID
        self.channel.permissions_for.return_value = SimpleNamespace(manage_messages=True,read_message_history=True)
        self.message = SimpleNamespace(id=55,channel=self.channel,author=SimpleNamespace(id=66),
                                       content="Anyone willing to sell GP?",attachments=[],stickers=[],delete=AsyncMock())
        self.channel.fetch_message = AsyncMock(return_value=self.message)
        self.guild = SimpleNamespace(me=object(),get_channel_or_thread=lambda _: self.channel)
        self.cog.store.insert(self.message,classify(self.message.content))

    async def quarantine(self):
        return await RWTMonitoring.quarantine_reviewed(self.cog,self.guild,self.cog.store.get(55))

    async def test_manual_quarantine_and_repeat(self):
        self.assertIsNone(await self.quarantine())
        self.message.delete.assert_awaited_once()
        self.assertEqual(self.cog.store.get(55)["removed"],1)
        self.assertIsNone(await self.quarantine())
        self.message.delete.assert_awaited_once()
        self.assertTrue(self.cog.store.resolve(55,"confirm",77))
        self.assertEqual(self.cog.store.adjustments(),{"direct_request":2})

    async def test_changed_text_does_not_delete(self):
        self.message.content = "Hello everyone"
        self.assertIsNotNone(await self.quarantine())
        self.message.delete.assert_not_awaited()
        self.assertEqual(self.cog.store.get(55)["status"],"pending")
        self.assertEqual(self.cog.store.adjustments(),{})

    async def test_missing_permissions_and_scope(self):
        self.channel.permissions_for.return_value.manage_messages = False
        self.assertIsNotNone(await self.quarantine())
        self.channel.permissions_for.return_value.manage_messages = True
        self.channel.category_id = 999
        self.assertIsNotNone(await self.quarantine())
        self.message.delete.assert_not_awaited()

    async def test_attachment_safety(self):
        self.message.attachments = [object()]
        self.assertIsNotNone(await self.quarantine())
        self.message.delete.assert_not_awaited()

    async def test_button_labels_and_styles(self):
        approve = ReviewButton(55,"dismiss").item
        quarantine = ReviewButton(55,"confirm").item
        self.assertEqual(approve.label,"Approve Message")
        self.assertEqual(approve.style,discord.ButtonStyle.success)
        self.assertEqual(quarantine.label,"Quarantine")
        self.assertEqual(quarantine.style,discord.ButtonStyle.danger)


class ReviewExampleTests(unittest.IsolatedAsyncioTestCase):
    async def test_example_is_inert(self):
        from cogs.rwt_monitoring_cog import example_payload, EXAMPLE_FOOTER
        embed,view = example_payload()
        self.assertIn("Example",embed.title)
        self.assertEqual(embed.footer.text,EXAMPLE_FOOTER)
        self.assertEqual([b.label for b in view.children],["Approve Message","Quarantine","Inconclusive"])
        self.assertTrue(all(b.disabled for b in view.children))
        self.assertTrue(all(b.custom_id.startswith("rwt-example:") for b in view.children))

    async def test_example_marker_persists_without_feedback(self):
        with tempfile.TemporaryDirectory() as folder:
            path=str(Path(folder)/"test.sqlite")
            store=Store(path)
            self.assertFalse(store.example_posted())
            store.record_example(123)
            self.assertTrue(Store(path).example_posted())
            self.assertEqual(store.adjustments(),{})


class CompactReviewLayoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_layout(self):
        from cogs.rwt_monitoring_cog import embed_for, view_for
        row = {"author_id":123,"channel_id":456,"id":789,"content":"Anyone selling GP?",
               "reason":"Direct request","score":95,"status":"pending","removed":0,
               "reviewer_id":None,"restore_state":""}
        embed = embed_for(row)
        self.assertEqual([f.name for f in embed.fields],["Member","Message","Reason","Detection score","Status"])
        self.assertEqual(embed.fields[0].value,"<@123>")
        self.assertEqual(embed.fields[1].value,f"Anyone selling GP?\n[Jump to message](https://discord.com/channels/{GUILD_ID}/456/789)")
        self.assertEqual([b.item.label for b in view_for(row).children],["Approve Message","Quarantine","Inconclusive"])
        row["content"] = "a"*2000
        self.assertLessEqual(len(embed_for(row).fields[1].value),1024)

    async def test_example_layout(self):
        from cogs.rwt_monitoring_cog import example_payload
        embed,view = example_payload()
        self.assertEqual([f.name for f in embed.fields],["Member","Message","Reason","Detection score","Status"])
        self.assertEqual(embed.fields[0].value,"Example member")
        self.assertIn("\nJump to message",embed.fields[1].value)
        self.assertTrue(all(b.disabled for b in view.children))
