"""Run with backend dependencies and PYTHONPATH=backend. No OpenAI calls or API keys."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
from fastapi import HTTPException
from multidict import CIMultiDict
from open_webui.utils import openai_rate_limit as limits
from open_webui.utils import provider_pacing


def reply(status=429, headers=None, body=b'{"error":{"code":"rate_limit_exceeded"}}'):
    return SimpleNamespace(
        status=status, headers=CIMultiDict(headers or {}), read=AsyncMock(return_value=body), close=Mock()
    )


class ProviderRequestTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 100.0
        self.delays = []
        for module in [limits, provider_pacing]:
            self.enterContext(patch.object(module, 'monotonic', lambda: self.now))

        async def advance(delay):
            self.delays.append(delay)
            self.now += delay

        self.enterContext(patch.object(limits, 'asyncio', SimpleNamespace(sleep=advance)))
        self.enterContext(patch.object(limits.random, 'uniform', side_effect=lambda lo, hi: lo))
        self.enterContext(
            patch.multiple(
                limits,
                _gate=limits.DelayGate(),
                ENABLE_OPENAI_RATE_LIMIT_HANDLING=True,
                OPENAI_RATE_LIMIT_MAX_WAIT=30,
                OPENAI_RATE_LIMIT_MAX_RETRIES=2,
                OPENAI_RATE_LIMIT_RPM=0,
            )
        )
        self.session = SimpleNamespace(request=AsyncMock())
        self.req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=None)))

    def post(self, key='shared', enabled=True):
        return limits.post_model_request(
            self.session,
            self.req,
            'https://provider.test/v1',
            enabled=enabled,
            url='https://provider.test/v1/responses',
            headers={'Authorization': key},
            data=b'{}',
        )

    def test_hint_parsing_and_allowlist(self):
        with patch.object(limits, 'time', return_value=0):
            self.assertEqual(
                limits._retry_after({'retry-after': 'Thu, 01 Jan 1970 00:00:03 GMT', 'retry-after-ms': '800'}), 3
            )
        self.assertEqual(limits._retry_after({'retry-after': '.4', 'retry-after-ms': '800'}), 0.8)
        for invalid in ('-1', 'nan', 'inf', 'tomorrow', ''):
            self.assertIsNone(limits._retry_after({'retry-after': invalid}))
        self.assertEqual(limits._reset_seconds('6m0s250ms'), 360.25)
        self.assertEqual(limits._reset_seconds('6m0sx'), 0)
        self.assertEqual(
            limits.rate_limit_headers({'Retry-After': '2', 'X-RateLimit-Remaining-Tokens': '0', 'Set-Cookie': 'no'}),
            {'Retry-After': '2', 'X-RateLimit-Remaining-Tokens': '0'},
        )

    async def test_attempt_limit_and_exponential_backoff(self):
        first, second, last = reply(), reply(), reply()
        self.session.request.side_effect = [first, second, last]
        self.assertIs(await self.post(), last)
        self.assertEqual(self.delays, [0.5, 1])
        first.close.assert_called_once()
        second.close.assert_called_once()
        last.close.assert_not_called()
        self.assertEqual(self.session.request.await_args_list, [self.session.request.await_args] * 3)

    async def test_total_wait_not_per_attempt_and_budget_is_shared(self):
        first, last = reply(headers={'Retry-After': '20'}), reply(headers={'retry-after-ms': '15000'})
        self.session.request.side_effect = [first, last, reply(200)]
        self.assertIs(await self.post(), last)
        self.assertEqual(self.delays, [20])
        with patch.object(limits, 'OPENAI_RATE_LIMIT_MAX_WAIT', 0), self.assertRaises(HTTPException) as caught:
            await self.post()
        self.assertEqual((caught.exception.status_code, caught.exception.headers['Retry-After']), (429, '15'))
        self.assertEqual((await self.post('different')).status, 200)
        self.assertEqual(self.session.request.await_count, 3)

    async def test_terminal_errors_and_streams_are_not_replayed(self):
        cases = [
            reply(body=b'{"error":{"code":"insufficient_quota"}}'),
            reply(body=b'{"error":{"type":"insufficient_quota"}}'),
            reply(body=b'{"error":{"code":"billing_hard_limit_reached"}}'),
            reply(headers={'x-should-retry': 'false'}),
            reply(400),
            reply(503),
            reply(429, {'Content-Type': 'text/event-stream'}),
            reply(200, {'Content-Type': 'text/event-stream'}),
        ]
        for code in ('credit_balance_exhausted', 'api_key_spend_limit_exceeded', 'organization_usage_limit_exceeded'):
            cases.insert(0, reply(body=limits.JSONCodec.dumps({'error': {'code': code}}).encode()))
        for result in cases:
            self.session.request.return_value = result
            self.assertIs(await self.post(), result)
        self.assertEqual(self.session.request.await_count, len(cases))
        for result in cases[-5:]:
            result.read.assert_not_awaited()
        self.assertEqual(self.delays, [])

    async def test_successful_budget_reset_and_opt_in_rpm(self):
        self.session.request.return_value = reply(
            200,
            {
                'X-RateLimit-Remaining-Requests': '0',
                'x-ratelimit-reset-requests': '2s',
                'x-ratelimit-remaining-tokens': '0',
                'x-ratelimit-reset-tokens': '3s500ms',
            },
        )
        await self.post()
        self.session.request.return_value = reply(200)
        with patch.object(limits, 'OPENAI_RATE_LIMIT_RPM', 30):
            await self.post()
            await self.post()
        self.assertEqual(self.delays, [3.5, 2])

    async def test_cancellation_transport_and_bypass(self):
        first = reply()
        self.session.request.return_value = first
        with (
            patch.object(limits.asyncio, 'sleep', side_effect=asyncio.CancelledError),
            self.assertRaises(asyncio.CancelledError),
        ):
            await self.post()
        first.close.assert_called_once()
        self.session.request.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            await self.post('other')
        self.assertEqual(self.session.request.await_count, 2)
        self.session.request.side_effect = None
        for globally_enabled in (True, False):
            ignored = reply()
            self.session.request.return_value = ignored
            with patch.object(limits, 'ENABLE_OPENAI_RATE_LIMIT_HANDLING', globally_enabled):
                self.assertIs(await self.post(enabled=not globally_enabled), ignored)
            ignored.read.assert_not_awaited()

    async def test_real_http_retries_preserve_post_and_successful_sse(self):
        seen = []

        async def provider(request):
            seen.append((request.method, await request.read(), request.headers['Authorization']))
            if len(seen) == 1:
                return web.json_response(
                    {'error': {'code': 'rate_limit_exceeded'}}, status=429, headers={'Retry-After': '1'}
                )
            return web.Response(body=b'data: hello\n\ndata: [DONE]\n\n', content_type='text/event-stream')

        app = web.Application()
        app.router.add_post('/responses', provider)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            url = str(server.make_url('/responses'))
            async with await limits.post_model_request(
                session, self.req, url, url=url, data=b'{"stream":true}', headers={'Authorization': 'test'}
            ) as response:
                self.assertEqual(await response.content.read(), b'data: hello\n\ndata: [DONE]\n\n')
        self.assertEqual(seen, [('POST', b'{"stream":true}', 'test')] * 2)
        self.assertEqual(self.delays, [1])
