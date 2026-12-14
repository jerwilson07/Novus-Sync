import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
import aiohttp
from wom_read_retry import get_json, retry_delay


def response(status, headers=None, data=None):
    r=MagicMock(status=status, headers=headers or {})
    r.json=AsyncMock(return_value=data)
    cm=MagicMock()
    cm.__aenter__=AsyncMock(return_value=r)
    cm.__aexit__=AsyncMock(return_value=False)
    return cm,r


class WOMReadRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_temporary_server_failure_retries_only_once(self):
        a,_=response(503)
        b,r=response(200,data={"id":1})
        session=MagicMock()
        session.get.side_effect=[a,b]
        with patch("wom_read_retry.asyncio.sleep",new_callable=AsyncMock) as sleep:
            self.assertEqual(await get_json(session,"https://example.test",headers={}), (200,{"id":1}))
        self.assertEqual(session.get.call_count,2)
        sleep.assert_awaited_once_with(1.0)
        r.json.assert_awaited_once()

    async def test_long_rate_limit_is_not_retried(self):
        a,r=response(429,{"Retry-After":"120"})
        session=MagicMock()
        session.get.return_value=a
        with patch("wom_read_retry.asyncio.sleep",new_callable=AsyncMock) as sleep:
            self.assertEqual(await get_json(session,"https://example.test",headers={}), (429,None))
        session.get.assert_called_once()
        sleep.assert_not_awaited()
        r.json.assert_not_awaited()

    async def test_non_retryable_status_returns_without_retry(self):
        a,_=response(403)
        session=MagicMock()
        session.get.return_value=a
        self.assertEqual(await get_json(session,"https://example.test",headers={}), (403,None))
        session.get.assert_called_once()

    async def test_connection_failure_is_bounded(self):
        session=MagicMock()
        session.get.side_effect=aiohttp.ClientConnectionError("offline")
        with patch("wom_read_retry.asyncio.sleep",new_callable=AsyncMock):
            with self.assertRaises(aiohttp.ClientConnectionError):
                await get_json(session,"https://example.test",headers={})
        self.assertEqual(session.get.call_count,2)

    def test_retry_after_bounds(self):
        self.assertEqual(retry_delay(429,{"Retry-After":"2"}),2)
        self.assertIsNone(retry_delay(429,{}))
        self.assertIsNone(retry_delay(503,{"Retry-After":"nan"}))
        self.assertIsNone(retry_delay(503,{"Retry-After":"invalid"}))
