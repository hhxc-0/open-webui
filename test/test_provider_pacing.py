import asyncio
import os
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from open_webui.utils import provider_pacing as pacing


class DelayGateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.gate = pacing.DelayGate()
        self.clock = self.enterContext(patch.object(pacing, 'monotonic', return_value=100.0))

    async def test_concurrent_try_does_not_queue(self):
        waits = await asyncio.gather(*(self.gate.wait_time('a', 2) for _ in range(30)))
        self.assertEqual(sorted(waits), [0] + [2] * 29)
        self.assertEqual(await self.gate.wait_time('b', 1), 0)
        self.clock.return_value += 1.5
        self.assertEqual(await self.gate.wait_time('a', 100), 0.5)
        self.clock.return_value += 0.5
        self.assertEqual(await self.gate.wait_time('a', 3), 0)
        self.assertEqual(await self.gate.wait_time('a', 0), 3)

    async def test_outage_extends_but_never_shortens(self):
        redis = AsyncMock()
        redis.eval.return_value = 0
        self.assertEqual(await self.gate.wait_time('a', 4, redis), 0)
        redis.eval.side_effect = ConnectionError()
        self.assertEqual(await self.gate.wait_time('b', 2, redis), 0)
        self.assertEqual(await self.gate.wait_time('b', 2, redis), 2)
        await self.gate.defer('a', 1, redis)
        self.assertEqual(await self.gate.wait_time('a', 0, redis), 4)
        await self.gate.defer('a', 8, redis)
        self.clock.return_value += 3
        self.assertEqual(await self.gate.wait_time('a', 1, redis), 5)
        redis.eval.side_effect = None  # Redis recovered without the local defer.
        self.assertEqual(await self.gate.wait_time('a', 1, redis), 5)
        self.clock.return_value += 5
        self.assertEqual(await self.gate.wait_time('a', 0), 0)

    async def test_ttl_bounds_and_local_cleanup(self):
        with patch.object(pacing, '_MAX_KEYS', 3):
            for i in range(10):
                await self.gate.defer(str(i), 2)
            self.assertLessEqual(len(self.gate._until), 3)
            self.clock.return_value += 61
            await self.gate.defer('long', float('inf'))
            self.assertEqual(set(self.gate._until), {'long'})
            self.assertEqual(await self.gate.wait_time('long', 0), 86400)
        for duration in [0, -1, float('nan')]:
            self.assertEqual(await self.gate.wait_time('zero', duration), 0)
        self.assertEqual(await self.gate.wait_time('zero', 0.0001), 0)
        self.assertAlmostEqual(await self.gate.wait_time('zero', 1), 0.001)


@unittest.skipUnless(os.getenv('PACING_TEST_REDIS_URL'), 'set PACING_TEST_REDIS_URL to run against Redis')
class RedisDelayGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_admission_defer_and_expiry(self):
        from redis.asyncio import Redis

        key = f'test:pacing:{uuid4().hex}'
        redis = await self.enterAsyncContext(Redis.from_url(os.environ['PACING_TEST_REDIS_URL']))

        async def cleanup():
            await redis.delete(key)

        self.addAsyncCleanup(cleanup)
        # Independent gates: the only shared state here is the Redis key.
        waits = await asyncio.gather(*(pacing.DelayGate().wait_time(key, 2, redis) for _ in range(20)))
        self.assertEqual(waits.count(0), 1)
        self.assertTrue(all(0 <= wait <= 2 for wait in waits))
        observer = pacing.DelayGate()
        await observer.defer(key, 10, redis)
        await pacing.DelayGate().defer(key, 0.1, redis)
        self.assertGreater(await pacing.DelayGate().wait_time(key, 100, redis), 8)
        self.assertLessEqual(await redis.pttl(key), 10000)  # Denial didn't reserve 100s.
        self.assertGreater(await observer.wait_time(key, 0), 8)  # Local outage shadow.
        await redis.delete(key)
        self.assertEqual(await pacing.DelayGate().wait_time(key, 0.03, redis), 0)
        await asyncio.sleep(0.06)
        self.assertEqual(await pacing.DelayGate().wait_time(key, 1, redis), 0)
        self.assertGreater(await redis.pttl(key), 0)
