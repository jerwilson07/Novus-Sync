import asyncio
import datetime as dt
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from cogs.runeprofile_cog import RuneProfileCog, cooldown_seconds


class RuneProfileCooldownTests(unittest.IsolatedAsyncioTestCase):
    def test_numeric_and_invalid_retry_after(self):
        self.assertEqual(cooldown_seconds("120"),120)
        self.assertEqual(cooldown_seconds("1"),60)
        self.assertEqual(cooldown_seconds("inf"),60)
        self.assertEqual(cooldown_seconds("nan"),60)
        self.assertEqual(cooldown_seconds("invalid"),60)

    def test_http_date(self):
        now=dt.datetime(2026,12,13,12,tzinfo=dt.timezone.utc)
        self.assertEqual(cooldown_seconds("Sun, 13 Dec 2026 12:05:00 GMT",now),300)

    async def test_active_cooldown_releases_lock_without_http_or_sleep(self):
        http=MagicMock()
        cog=SimpleNamespace(lock=asyncio.Lock(), bot=SimpleNamespace(http_session=http),
                            _rate_limit_until=asyncio.get_running_loop().time()+120)
        with patch("cogs.runeprofile_cog.asyncio.sleep",new_callable=AsyncMock) as sleep:
            self.assertEqual(await RuneProfileCog.request(cog,"Example"),(None,429))
        http.get.assert_not_called()
        sleep.assert_not_awaited()
        self.assertFalse(cog.lock.locked())

    async def test_audit_defers_rate_limit_to_scheduler(self):
        cog=SimpleNamespace(request=AsyncMock(return_value=(None,429)))
        with patch("cogs.runeprofile_cog.asyncio.sleep",new_callable=AsyncMock) as sleep:
            self.assertEqual(await RuneProfileCog.audit_request(cog,"Example"),(None,429))
        cog.request.assert_awaited_once()
        sleep.assert_not_awaited()
