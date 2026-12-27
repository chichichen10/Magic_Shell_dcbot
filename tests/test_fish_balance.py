import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from fish import CREDIT_URL, FishBalance


class FishBalanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.wallet = FishBalance()
        self.now = 1000
        self.client = AsyncMock()
        session = AsyncMock()
        session.__aenter__.return_value = self.client
        client_patch = patch("fish.httpx.AsyncClient", return_value=session)
        clock_patch = patch("fish.monotonic", side_effect=lambda: self.now)
        client_patch.start()
        clock_patch.start()
        self.addCleanup(client_patch.stop)
        self.addCleanup(clock_patch.stop)

    def response(self, status=200, *, headers=None, **data):
        return httpx.Response(status, request=httpx.Request("GET", CREDIT_URL), headers=headers, json=data)

    async def test_concurrent_viewers_share_one_request_and_cache(self):
        self.client.get.return_value = self.response(credit="10", available_credit="8.123456", user_id="private")
        results = await asyncio.gather(*(self.wallet.get("secret") for _ in range(10)))
        self.assertEqual(results[0]["balance"], "8.123456")
        self.assertEqual(set(results[0]), {"balance", "checked_at", "error"})
        self.assertTrue(all(result == results[0] for result in results))
        self.client.get.assert_awaited_once_with(CREDIT_URL, headers={"Authorization": "Bearer secret"})
        self.now += 59
        self.assertEqual(await self.wallet.get("secret"), results[0])
        self.client.get.assert_awaited_once()
        self.now += 1
        self.client.get.return_value = self.response(credit="7.5")
        self.assertEqual((await self.wallet.get("secret"))["balance"], "7.5")
        self.assertEqual(self.client.get.await_count, 2)

    async def test_rate_limit_respects_retry_after_and_keeps_previous_balance(self):
        self.client.get.side_effect = [self.response(credit="5"),
                                       self.response(429, headers={"Retry-After": "180"}),
                                       self.response(credit="4")]
        initial = await self.wallet.get("secret")
        self.now += 60
        limited = await self.wallet.get("secret")
        self.assertEqual(limited, initial | {"error": "rate_limited"})
        self.now += 179
        self.assertEqual(await self.wallet.get("secret"), limited)
        self.assertEqual(self.client.get.await_count, 2)
        self.now += 1
        self.assertEqual((await self.wallet.get("secret"))["balance"], "4")
        self.assertEqual(self.client.get.await_count, 3)

    async def test_retries_back_off_and_key_changes_clear_old_balance(self):
        self.client.get.side_effect = [self.response(credit="3"), self.response(503), self.response(503),
                                       self.response(401)]
        self.assertEqual((await self.wallet.get(None))["error"], "not_configured")
        self.client.get.assert_not_awaited()
        await self.wallet.get("first")
        self.now += 60
        self.assertEqual((await self.wallet.get("first"))["error"], "unavailable")
        self.now += 60
        await self.wallet.get("first")
        self.now += 60
        self.assertEqual((await self.wallet.get("first"))["balance"], "3")
        self.assertEqual(self.client.get.await_count, 3)
        self.assertEqual(await self.wallet.get("second"),
                         {"balance": None, "checked_at": None, "error": "unauthorized"})
