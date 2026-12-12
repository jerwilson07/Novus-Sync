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
