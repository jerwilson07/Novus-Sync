import os
import unittest
from unittest.mock import patch, AsyncMock, MagicMock
from cogs.native_info_cog import build_embed, asset_for, NativeInfo, GUILD_ID, COMMANDS, COLOR, ARTWORK_URLS, PATHWAYS

class NativeInfoTests(unittest.IsolatedAsyncioTestCase):
    def test_embeds(self):
        for name in COMMANDS:
            embed = build_embed(name)
            self.assertEqual(embed.color.value, COLOR)
            if name in ARTWORK_URLS:
                self.assertIsNone(embed.title)
                self.assertIsNone(embed.description)
            else:
                self.assertTrue(embed.description.startswith("## NOVUS | "))
                self.assertLessEqual(len(embed.description), 4096)
            self.assertLessEqual(len(embed), 6000)
            for field in embed.fields:
                self.assertLessEqual(len(field.value), 1024)

    def test_current_rank_policy(self):
        ranks = build_embed("ranks").description.split("### Membership Ranks", 1)[1]
        self.assertIn("<@&1533599400427913236>\n-# 1 month", ranks)
        self.assertIn("<@&1532834507705684170>\n-# Full membership", ranks)
        self.assertNotIn("1581964748151324762", ranks)

    def test_pathway_consistency(self):
        reqs = build_embed("reqs").description
        self.assertEqual(reqs.count("\n- **"), 3)
        self.assertLess(reqs.index("### Trial Membership Pathways"), reqs.index("Use `!trial`"))
        trial = build_embed("trial")
        for title, duration, action in PATHWAYS:
            self.assertIn(title, reqs)
            self.assertIn(action, reqs)
            self.assertIn(title, trial.description)
            self.assertIn(action, trial.description.replace("**", ""))
            self.assertIn(f"-# Duration: {duration}", trial.description)
        self.assertIn("200+ raid KC", build_embed("reqs").description)
        self.assertIn("100+ raid KC", build_embed("reqs").description)

    def test_consolidated_welcome_links(self):
        welcome = build_embed("welcome").description
        self.assertEqual(welcome.count("<#1532828125048733777>"), 1)
        self.assertEqual(welcome.count("<#1533481323883401216>"), 1)
        self.assertNotIn("1532961221698129990", welcome)
        self.assertNotIn("1558346492144656465", welcome)

    def test_default_artwork(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(asset_for("reqs").name, "reqs.png")
            self.assertEqual(asset_for("trial").name, "rpp.png")
            self.assertIsNone(asset_for("icon"))

    async def test_animated_artwork(self):
        message = MagicMock()
        message.author.bot = False
        message.guild.id = GUILD_ID
        message.channel.id = 123
        message.channel.send = AsyncMock()
        cog = NativeInfo(MagicMock())
        with patch.dict(os.environ, {"NOVUS_NATIVE_INFO_ENABLED":"true", "NOVUS_NATIVE_INFO_CHANNELS":"123"}, clear=True):
            for name in ("icon", "banner"):
                message.content = "!" + name
                await cog.on_message(message)
                kwargs = message.channel.send.call_args.kwargs
                self.assertEqual(kwargs["embed"].image.url, ARTWORK_URLS[name])
                self.assertNotIn("file", kwargs)
        self.assertEqual(message.channel.send.await_count, 2)

    async def test_rollout_gate(self):
        message = MagicMock()
        message.author.bot = False
        message.guild.id = GUILD_ID
        message.channel.id = 123
        message.content = "!welcome"
        message.channel.send = AsyncMock()
        cog = NativeInfo(MagicMock())
        with patch.dict(os.environ, {}, clear=True):
            await cog.on_message(message)
            message.channel.send.assert_not_awaited()
        with patch.dict(os.environ, {"NOVUS_NATIVE_INFO_ENABLED":"true"}, clear=True):
            await cog.on_message(message)
            message.channel.send.assert_not_awaited()
        with patch.dict(os.environ, {"NOVUS_NATIVE_INFO_ENABLED":"true", "NOVUS_NATIVE_INFO_CHANNELS":"123"}, clear=True):
            await cog.on_message(message)
            message.channel.send.assert_awaited_once()
            self.assertFalse(message.channel.send.call_args.kwargs["allowed_mentions"].everyone)

if __name__ == "__main__":
    unittest.main()
