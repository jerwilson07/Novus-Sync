"""Narrow hot-reload pilot for the shipped, read-only server export extension.

Do not fetch or execute remote code. Stateful cogs, active views, task loops,
ticket workflows and command schema changes require the normal CI deployment.
"""
import asyncio

EXPORT_EXTENSION = "cogs.server_export_cog"


def export_lock(bot):
    lock = getattr(bot, "_novus_export_reload_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        bot._novus_export_reload_lock = lock
    return lock


async def reload_readonly_export(bot):
    lock = export_lock(bot)
    if lock.locked():
        raise ValueError("An export or reload is running; retry after it finishes")
    async with lock:
        if EXPORT_EXTENSION not in bot.extensions or bot.get_cog("ServerExportCog") is None:
            raise ValueError("Server export extension is not loaded")
        if bot.tree.get_command("serverexport") is None:
            raise ValueError("Server export command unavailable")
        # discord.py reload_extension rolls back its registration on setup failure.
        # No tree.sync: this pilot must not change the public command schema.
        await bot.reload_extension(EXPORT_EXTENSION)
        if bot.get_cog("ServerExportCog") is None or bot.tree.get_command("serverexport") is None:
            raise RuntimeError("Reload verification failed; use normal deployment")
