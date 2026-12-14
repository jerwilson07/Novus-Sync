import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from novus_safe_reload import EXPORT_EXTENSION, export_lock, reload_readonly_export


class SafeReloadTests(unittest.IsolatedAsyncioTestCase):
    def bot(self):
        return SimpleNamespace(extensions={EXPORT_EXTENSION: object()},
            get_cog=Mock(return_value=object()),
            tree=SimpleNamespace(get_command=Mock(return_value=object()),sync=AsyncMock()),
            reload_extension=AsyncMock())

    async def test_only_readonly_extension_is_reloaded_without_command_sync(self):
        bot=self.bot()
        await reload_readonly_export(bot)
        bot.reload_extension.assert_awaited_once_with(EXPORT_EXTENSION)
        bot.tree.sync.assert_not_awaited()
        self.assertFalse(export_lock(bot).locked())

    async def test_inflight_export_refuses_reload(self):
        bot=self.bot()
        async with export_lock(bot):
            with self.assertRaisesRegex(ValueError,"running"):
                await reload_readonly_export(bot)
        bot.reload_extension.assert_not_awaited()

    async def test_missing_extension_refuses_reload(self):
        bot=self.bot()
        bot.extensions={}
        with self.assertRaises(ValueError):
            await reload_readonly_export(bot)
        bot.reload_extension.assert_not_awaited()

    async def test_failure_releases_lock_and_does_not_sync(self):
        bot=self.bot()
        bot.reload_extension.side_effect=RuntimeError("setup failed")
        with self.assertRaises(RuntimeError):
            await reload_readonly_export(bot)
        self.assertFalse(export_lock(bot).locked())
        bot.tree.sync.assert_not_awaited()

    async def test_missing_command_refuses_reload(self):
        bot=self.bot()
        bot.tree.get_command.return_value=None
        with self.assertRaises(ValueError):
            await reload_readonly_export(bot)
        bot.reload_extension.assert_not_awaited()


class DiscordExtensionIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_loader_preserves_other_commands_and_shared_lock(self):
        import discord
        from discord import app_commands
        from discord.ext import commands

        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())

        @app_commands.command(name="unrelated", description="Unrelated maintenance sentinel")
        async def unrelated(interaction: discord.Interaction):
            pass

        async with bot:
            bot.tree.add_command(unrelated)
            await bot.load_extension(EXPORT_EXTENSION)
            original_cog = bot.get_cog("ServerExportCog")
            original_command = bot.tree.get_command("serverexport")
            self.assertIsNotNone(original_cog)
            self.assertIsNotNone(original_command)
            original_names = {command.name for command in bot.tree.get_commands()}
            lock = export_lock(bot)

            with unittest.mock.patch.object(bot.tree, "sync", new_callable=AsyncMock) as sync:
                for _ in range(2):
                    await reload_readonly_export(bot)
                    self.assertIsNot(bot.get_cog("ServerExportCog"), original_cog)
                    self.assertIsNotNone(bot.tree.get_command("serverexport"))
                    self.assertIs(bot.tree.get_command("unrelated"), unrelated)
                    self.assertEqual({command.name for command in bot.tree.get_commands()}, original_names)
                    self.assertIs(export_lock(bot), lock)
                    self.assertFalse(lock.locked())
                sync.assert_not_awaited()
