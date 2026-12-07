"""Focused API key pool tests. No OpenAI credentials or external requests are needed."""

import asyncio
import json
import os
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import aiohttp
import httpx
from aiohttp import web
from aiohttp.test_utils import TestServer
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from open_webui.internal.db import get_async_db_context
from open_webui.models.chats import Chat
from open_webui.models.openai_key_pools import KeyPool, SharedKey, get_saved_assignment, set_saved_assignment
from open_webui.routers import openai
from open_webui.utils import chat, middleware, openai_key_pools as pools
from open_webui.utils.auth import get_current_user
from pydantic import ValidationError
from sqlalchemy import delete


def row(number, *, project=None, admin=None, high=100, low=50):
    return SharedKey(
        id=uuid4(),
        api_key=f'api-{number}',
        admin_key=admin or f'admin-{number}',
        project_id=project or f'project-{number}',
        high_limit=high,
        low_limit=low,
    )


def pool(*rows):
    return KeyPool(id=uuid4(), name='Fixture pool', shared_keys=list(rows), protected_key='protected-fixture')


class Clock(datetime):
    value = datetime(2026, 12, 6, 23, 55, tzinfo=UTC)

    @classmethod
    def now(cls, tz=None):
        return cls.value.astimezone(tz)


class KeyPoolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.usage = pools.ProjectUsage()
        Clock.value = datetime(2026, 12, 6, 23, 55, tzinfo=UTC)
        self.enterContext(patch.multiple(pools, datetime=Clock, project_usage=self.usage))

    async def new_chat(self):
        chat_id = str(uuid4())
        async with get_async_db_context() as db:
            db.add(
                Chat(id=chat_id, user_id='fixture-owner', title='Key pool test', chat={}, created_at=1, updated_at=1)
            )
            await db.commit()
        self.addAsyncCleanup(self.remove_chat, chat_id)
        return chat_id

    @staticmethod
    async def remove_chat(chat_id):
        async with get_async_db_context() as db:
            await db.execute(delete(Chat).where(Chat.id == chat_id))
            await db.commit()

    async def test_utc_project_totals_follow_pages_and_count_each_token_once(self):
        requests = []

        async def completions(request):
            requests.append((dict(request.query), request.headers['Authorization']))
            if request.query.get('page'):
                return web.json_response(
                    {
                        'has_more': False,
                        'data': [
                            {
                                'results': [
                                    {'model': 'gpt-5.4-mini-2026-03-17', 'input_tokens': 10, 'output_tokens': 2},
                                    {'model': 'gpt-5.4-miniature', 'input_tokens': 3, 'output_tokens': 4},
                                ]
                            }
                        ],
                    }
                )
            return web.json_response(
                {
                    'has_more': True,
                    'next_page': 'second-page',
                    'data': [
                        {
                            'results': [
                                {'model': 'o1-mini', 'input_tokens': 15, 'output_tokens': 8, 'num_model_requests': 4},
                                {'model': 'gpt-6', 'input_tokens': 75, 'output_tokens': 25, 'input_cached_tokens': 45},
                                {'model': None, 'input_tokens': 5, 'output_tokens': 6},
                            ]
                        }
                    ],
                }
            )

        app = web.Application()
        app.router.add_get('/v1/organization/usage/completions', completions)
        async with TestServer(app) as upstream, aiohttp.ClientSession() as session:
            with patch.multiple(
                pools, OPENAI_URL=str(upstream.make_url('/v1')), get_session=AsyncMock(return_value=session)
            ):
                reading = await pools.fetch_usage(row(1), Clock.now(UTC))
        self.assertEqual((reading.high, reading.low), (118, 35))
        self.assertEqual(
            requests,
            [
                (
                    {
                        'start_time': str(int(Clock.value.replace(hour=0, minute=0).timestamp())),
                        'end_time': str(int(Clock.value.timestamp())),
                        'project_ids[]': 'project-1',
                        'bucket_width': '1d',
                        'group_by[]': 'model',
                    },
                    'Bearer admin-1',
                ),
                ({**requests[0][0], 'page': 'second-page'}, 'Bearer admin-1'),
            ],
        )
        self.assertTrue(all(pools.is_low_model(f'{model}-preview') for model in pools.LOW_MODELS))

    async def test_exact_limit_and_shared_project_cache(self):
        first = row(1, high=100)
        second = row(2, project=first.project_id, admin=first.admin_key, high=101)
        config = pool(first, second)
        load = AsyncMock(return_value=pools.UsageReading(Clock.now(UTC), 100, 20))
        with patch.object(pools, 'fetch_with_retries', load):
            chat_id = await self.new_chat()
            turn = pools.ChatKeyPoolTurn(chat_id, None, None)
            self.assertEqual(await turn.select(config, 'gpt-6'), second.api_key)
            self.assertEqual((await pools.get_pool_status(None, chat_id, config))['position'], 2)
            self.assertEqual((await pools.get_pool_status(None, chat_id, config))['high_used'], 100)
            self.assertEqual(load.await_count, 1)
            restricted = config.model_copy(update={'shared_keys': [first]})
            another = pools.ChatKeyPoolTurn(await self.new_chat(), None, None)
            self.assertEqual(await another.select(restricted, 'gpt-6'), restricted.protected_key)
            another.finished()
            self.assertEqual(load.await_count, 1)
            self.assertEqual(
                (await pools.get_pool_status(None, another.chat_id, restricted))['assignment'], 'protected'
            )

    async def test_concurrent_selection_reorder_removal_and_rollover(self):
        first, second = row(1), row(2)
        config = pool(first, second)
        chat_id = await self.new_chat()
        one, two = (pools.ChatKeyPoolTurn(chat_id, None, None) for _ in range(2))

        async def reading(key):
            await asyncio.sleep(0)
            return pools.UsageReading(Clock.now(UTC), 100 if key == first else 0, 0)

        load = AsyncMock(side_effect=reading)
        with patch.object(pools, 'fetch_with_retries', load):
            first_key, other_key = await asyncio.gather(one.select(config, 'gpt-6'), two.select(config, 'gpt-5-mini'))
            self.assertEqual(first_key, other_key)
            winner = next(key for key in (first, second) if key.api_key == first_key)
            self.assertEqual(await get_saved_assignment(chat_id, str(config.id)), str(winner.id))
            config.shared_keys = [key for key in (first, second) if key != winner] + [winner]
            self.assertEqual((await pools.get_pool_status(None, chat_id, config))['position'], 2)

            before = load.await_count
            Clock.value += timedelta(minutes=5, seconds=1)
            self.assertEqual(await one.select(config, 'gpt-6'), first_key)
            self.assertEqual(load.await_count, before)
            self.assertIsNone((await pools.get_pool_status(None, chat_id, config))['high_used'])

            config.shared_keys = config.shared_keys[:-1]
            self.assertEqual(await one.select(config, 'gpt-5-mini'), config.shared_keys[0].api_key)
            self.assertEqual(load.await_count, before + 1)
            self.assertEqual((await pools.get_pool_status(None, chat_id, config))['position'], 1)
        await self.remove_chat(chat_id)
        self.assertIsNone(await get_saved_assignment(chat_id, str(config.id)))

    async def test_temporary_chat_assignment_survives_socket_reattachment(self):
        chat_id = f'temporary:socket-one:{uuid4()}'
        owner = 'fixture-owner'
        self.addCleanup(chat._temporary_chat_owners.pop, chat_id, None)
        self.assertTrue(
            await chat.register_temporary_chat_session(None, chat_id, owner, 'socket-one', owner, create=True)
        )
        selected = row(1)
        config = pool(selected)
        a, b = (pools.ChatKeyPoolTurn(chat_id, None, None) for _ in range(2))
        with patch.object(
            pools, 'fetch_with_retries', AsyncMock(return_value=pools.UsageReading(Clock.now(UTC), 0, 0))
        ):
            self.assertEqual(
                await asyncio.gather(a.select(config, 'gpt-6'), b.select(config, 'gpt-5-mini')),
                [selected.api_key, selected.api_key],
            )
            self.assertTrue(await chat.register_temporary_chat_session(None, chat_id, owner, 'socket-two', owner))
        self.assertEqual((await chat.get_temporary_chat(None, chat_id))['session_id'], 'socket-two')
        self.assertEqual(await a.select(config, 'gpt-6'), selected.api_key)

    async def test_retry_timing_recovery_and_permanent_failure(self):
        key = row(1)
        reading = pools.UsageReading(Clock.now(UTC), 12, 34)
        fetch = AsyncMock(side_effect=[pools.AdminAPIError(429, 3), pools.AdminAPIError(502, None), reading])
        sleep = AsyncMock()
        with patch.object(pools, 'fetch_usage', fetch), patch.object(asyncio, 'sleep', sleep):
            self.assertEqual(await pools.fetch_with_retries(key), reading)
            self.assertEqual([call.args[0] for call in sleep.await_args_list], [3, 2])
            fetch.reset_mock(side_effect=True)
            fetch.side_effect = pools.AdminAPIError(401, None)
            with self.assertRaises(pools.AdminAPIError):
                await pools.fetch_with_retries(key)
            self.assertEqual(fetch.await_count, 1)
            fetch.reset_mock(side_effect=True)
            fetch.side_effect = pools.AdminAPIError(429, 90)
            with self.assertRaises(pools.AdminAPIError):
                await pools.fetch_with_retries(key)
            self.assertEqual(fetch.await_count, 1)

    async def test_total_refresh_budget_includes_slow_requests(self):
        async def slow_fetch(*args):
            await asyncio.sleep(1)

        with patch.multiple(pools, REFRESH_BUDGET=0.05, fetch_usage=slow_fetch):
            with self.assertRaises(TimeoutError):
                await pools.fetch_with_retries(row(1))

    async def test_reply_during_refresh_gets_its_own_followup_snapshot(self):
        key = row(1)
        started, release = asyncio.Event(), asyncio.Event()

        async def fetch(_row):
            queried_at = Clock.now(UTC)
            started.set()
            await release.wait()
            return pools.UsageReading(queried_at, 1, 1)

        with patch.object(pools, 'fetch_with_retries', AsyncMock(side_effect=fetch)) as load:
            previous = self.usage.refresh(key, None)
            await started.wait()
            Clock.value += timedelta(seconds=1)
            self.usage.refresh(key, None, after_reply=True)
            release.set()
            await previous
            if followup := self.usage.refreshes.get(self.usage.key(key)):
                await followup.task
            self.assertEqual(load.await_count, 2)
        snapshot = await self.usage.snapshot(key, None)
        self.assertIsNotNone(snapshot.fresh(Clock.value + timedelta(seconds=59)))
        self.assertIsNone(snapshot.fresh(Clock.value + timedelta(seconds=60)))

    async def test_exhaustion_notifies_once_and_pause_lasts_full_hour(self):
        key = row(1)
        config = pool(key)
        chat_id = await self.new_chat()
        emit = AsyncMock()
        listener = pools.RefreshListener('fixture-owner', chat_id, emit)
        turn = pools.ChatKeyPoolTurn(chat_id, None, listener)
        initial = pools.UsageReading(Clock.now(UTC), 8, 5)
        self.usage.snapshots[self.usage.key(key)] = pools.UsageSnapshot(initial)
        fetch = AsyncMock(side_effect=pools.AdminAPIError(503, None))
        with patch.object(pools, 'fetch_usage', fetch), patch.object(asyncio, 'sleep', AsyncMock()):
            self.assertEqual(await turn.select(config, 'gpt-6'), key.api_key)
            turn.finished()
            one = self.usage.refresh(key, listener)
            two = self.usage.refresh(key, listener)
            self.assertIs(one, two)
            await one
        self.assertEqual(fetch.await_count, 3)
        pause = Clock.now(UTC).timestamp() + 3600
        self.assertEqual([c.args[0]['type'] for c in emit.await_args_list].count('chat:api_key_pool:paused'), 1)
        status = await pools.get_pool_status(None, chat_id, config)
        self.assertEqual((status['high_used'], status['stale'], status['paused_until']), (8, True, pause))
        Clock.value += timedelta(seconds=3599)
        self.assertIsNone(self.usage.refresh(key, listener))
        other = pools.ChatKeyPoolTurn(await self.new_chat(), None, None)
        self.assertEqual(await other.select(config, 'gpt-6'), config.protected_key)
        status = await pools.get_pool_status(None, chat_id, config)
        self.assertEqual((status['high_used'], status['paused_until']), (None, pause))
        self.assertEqual(await turn.select(config, 'gpt-6'), key.api_key)
        Clock.value += timedelta(seconds=1)
        load = AsyncMock(return_value=pools.UsageReading(Clock.now(UTC), 12, 9))
        with patch.object(pools, 'fetch_with_retries', load):
            turn.finished()
            await self.usage.refreshes[self.usage.key(key)].task
        self.assertEqual(load.await_count, 1)
        self.assertEqual((await pools.get_pool_status(None, chat_id, config))['low_used'], 9)
        self.assertEqual([c.args[0]['type'] for c in emit.await_args_list].count('chat:api_key_pool:paused'), 1)

    async def test_admin_retrieval_verification_and_public_status(self):
        first, second = row(1), row(2)
        config = pool(first, second)
        app = FastAPI()
        app.include_router(openai.router)
        app.state.redis = None
        model = {'id': 'gpt-5-mini', 'owned_by': 'openai', 'urlIdx': 0}
        app.state.OPENAI_MODELS = app.state.MODELS = {model['id']: model}
        user = SimpleNamespace(id='fixture-owner', role='user')
        app.dependency_overrides[get_current_user] = lambda: user
        key_config = {'key_pool_id': str(config.id)}
        runtime = (True, ['https://custom.example/v1'], ['direct'], {'0': key_config})
        admin_api = AsyncMock(
            side_effect=[
                {
                    'has_more': True,
                    'last_id': 'old',
                    'data': [
                        {'id': 'proj_active', 'status': 'active', 'name': 'Active'},
                        {'id': 'old', 'status': 'archived', 'name': 'Old'},
                    ],
                },
                {'has_more': False, 'data': []},
                {'id': 'proj_active', 'status': 'active'},
                pools.AdminAPIError(401, None),
            ]
        )
        verify = AsyncMock(return_value={'data': []})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            patchers = (
                patch.object(openai, 'get_key_pools', AsyncMock(return_value={str(config.id): config})),
                patch.object(openai, 'get_openai_runtime_config', AsyncMock(return_value=runtime)),
                patch.object(openai, 'verify_provider_key', verify),
                patch.object(openai, 'BYPASS_MODEL_ACCESS_CONTROL', True),
                patch.object(openai.Models, 'get_model_by_id', AsyncMock(return_value=None)),
                patch.object(pools, 'admin_get', admin_api),
            )
            for patcher in patchers:
                self.enterContext(patcher)
            self.assertEqual((await client.get('/key-pools')).status_code, 401)
            self.assertEqual((await client.post('/key-pools/verify-key', json={'key': 'x'})).status_code, 401)
            self.assertEqual(
                (await client.post('/key-pools/status', json={'model_ids': [model['id']]})).json(),
                [
                    {'assignment': 'unassigned', 'paused_until': None},
                ],
            )
            chat_id = await self.new_chat()
            await set_saved_assignment(chat_id, str(config.id), None, str(second.id))
            status = (
                await client.post('/key-pools/status', json={'chat_id': chat_id, 'model_ids': [model['id']]})
            ).json()
            self.assertEqual(
                status,
                [
                    {
                        'assignment': 'shared',
                        'position': 2,
                        'high_used': None,
                        'low_used': None,
                        'high_limit': 100,
                        'low_limit': 50,
                        'stale': False,
                        'paused_until': None,
                    }
                ],
            )
            user.id = 'other-user'
            self.assertEqual(
                (
                    await client.post('/key-pools/status', json={'chat_id': chat_id, 'model_ids': [model['id']]})
                ).status_code,
                404,
            )
            user.role = 'admin'
            self.assertEqual((await client.get('/key-pools')).json(), [config.model_dump(mode='json')])
            self.assertEqual(
                (await client.get('/key-pools/options')).json(), [{'id': str(config.id), 'name': config.name}]
            )
            self.assertEqual((await client.put('/key-pools', json=[])).status_code, 409)
            self.assertEqual(
                (await client.post('/key-pools/verify-key', json={'key': first.api_key})).json(), {'verified': True}
            )
            self.assertEqual(verify.await_args.args[2:4], (pools.OPENAI_URL, first.api_key))
            self.assertEqual(
                (
                    await client.post(
                        '/key-pools/verify-key', json={'key': config.protected_key, 'connection_index': 0}
                    )
                ).json(),
                {'verified': True},
            )
            self.assertEqual(verify.await_args.args[2:4], (runtime[1][0], config.protected_key))
            self.assertEqual(
                (await client.post('/key-pools/projects', json={'admin_key': first.admin_key})).json(),
                [{'id': 'proj_active', 'name': 'Active'}],
            )
            self.assertEqual(admin_api.await_args_list[1].args[2]['after'], 'old')
            self.assertEqual(
                (
                    await client.post(
                        '/key-pools/verify-project', json={'admin_key': first.admin_key, 'project_id': 'proj_active'}
                    )
                ).status_code,
                200,
            )
            self.assertEqual(
                (
                    await client.post(
                        '/key-pools/verify-project', json={'admin_key': second.admin_key, 'project_id': 'proj_active'}
                    )
                ).status_code,
                401,
            )
            self.assertEqual(admin_api.await_args.args, ('projects/proj_active', second.admin_key))

    def test_limit_validation_and_defaults(self):
        selected = SharedKey(id=uuid4(), api_key='api', admin_key='admin', project_id='project')
        self.assertEqual((selected.high_limit, selected.low_limit), (1000000, 10000000))
        for invalid in (0, -1, 1.5, True, '2'):
            with self.subTest(limit=invalid), self.assertRaises(ValidationError):
                SharedKey.model_validate({**selected.model_dump(), 'high_limit': invalid})

    async def test_provider_routes_and_final_replies_trigger_one_refresh(self):
        key = row(1)
        config = pool(key)
        requests = []
        reply = 'Fixture reply'

        def response_item():
            return {
                'id': 'msg_test',
                'type': 'message',
                'role': 'assistant',
                'status': 'completed',
                'content': [{'type': 'output_text', 'text': reply, 'annotations': []}],
            }

        async def upstream(request):
            requests.append((request.path, request.headers.get('Authorization')))
            if request.method == 'GET':
                return web.json_response({'data': [{'id': 'gpt-5.4-mini-2026-03-17'}]})
            body = await request.json()
            self.assertEqual(body['model'], 'gpt-5.4-mini-2026-03-17')
            if request.path.endswith('/responses'):
                result = {'id': 'resp_test', 'model': body['model'], 'status': 'completed', 'output': [response_item()]}
                if not body.get('stream'):
                    return web.json_response(result)
                frames = [
                    {
                        'type': 'response.output_item.added',
                        'output_index': 0,
                        'item': {**response_item(), 'content': [], 'status': 'in_progress'},
                    },
                    {'type': 'response.output_item.done', 'output_index': 0, 'item': response_item()},
                    {'type': 'response.completed', 'response': result},
                ]
            else:
                if not body.get('stream'):
                    return web.json_response({'choices': [{'message': {'content': reply}, 'finish_reason': 'stop'}]})
                frames = [
                    {'choices': [{'delta': {'content': reply}}]},
                    {'choices': [{'delta': {}, 'finish_reason': 'stop'}]},
                ]
            return web.Response(
                text=''.join(f'data: {json.dumps(frame)}\n\n' for frame in frames) + 'data: [DONE]\n\n',
                content_type='text/event-stream',
            )

        app = web.Application()
        for path in ('models', 'responses', 'chat/completions'):
            app.router.add_route('*', f'/v1/{path}', upstream)
        user = SimpleNamespace(id='fixture-owner', role='admin')
        model = 'fixture.gpt-5.4-mini-2026-03-17'
        available = {model: {'id': model, 'urlIdx': 0}}
        request = SimpleNamespace(
            state=SimpleNamespace(),
            app=SimpleNamespace(state=SimpleNamespace(OPENAI_MODELS=available, MODELS=available, redis=None)),
            cookies={},
        )
        config_db = {str(config.id): config}
        fetch = AsyncMock(return_value=pools.UsageReading(Clock.now(UTC), key.high_limit, 1))
        self.usage.snapshots[self.usage.key(key)] = pools.UsageSnapshot(fetch.return_value)

        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            custom_url = str(server.make_url('/v1'))
            original_post = openai.post_model_request

            async def post_local(session, request, base_url, **kwargs):
                if base_url == pools.OPENAI_URL:
                    kwargs['url'] = kwargs['url'].replace(pools.OPENAI_URL, custom_url, 1)
                return await original_post(session, request, base_url, **kwargs)

            for mock in (
                patch.object(openai, 'get_session', AsyncMock(return_value=session)),
                patch.object(openai, 'post_model_request', AsyncMock(side_effect=post_local)),
                patch.object(openai, 'get_key_pools', AsyncMock(return_value=config_db)),
                patch.object(openai.Config, 'get', AsyncMock(return_value=True)),
                patch.object(openai.Models, 'get_model_by_id', AsyncMock(return_value=None)),
                patch.object(openai, 'check_model_access', AsyncMock()),
                patch.object(pools, 'fetch_with_retries', fetch),
                patch.multiple(
                    middleware,
                    ENABLE_FUNCTIONS=False,
                    get_system_oauth_token=AsyncMock(return_value=None),
                    publish_chat_finished_event=AsyncMock(),
                    outlet_filter_handler=AsyncMock(),
                    background_tasks_handler=AsyncMock(),
                    log_model_usage=lambda *args: None,
                ),
            ):
                self.enterContext(mock)

            for url, api_type in ((pools.OPENAI_URL, ''), (custom_url, 'responses')):
                connection = {'key_pool_id': str(config.id), 'prefix_id': 'fixture', 'api_type': api_type}
                with patch.object(
                    openai, 'get_openai_connection', AsyncMock(return_value=(url, 'direct-key', connection))
                ):
                    for stream in (False, True):
                        with self.subTest(url=url, stream=stream):
                            chat_id = f'temporary:socket:{uuid4()}'
                            self.addCleanup(chat._temporary_chat_owners.pop, chat_id, None)
                            await chat.register_temporary_chat_session(
                                None, chat_id, user.id, 'socket', user.id, create=True
                            )
                            turn = pools.ChatKeyPoolTurn(chat_id, None, None)
                            metadata = {'chat_id': chat_id, 'message_id': str(uuid4()), 'user_id': user.id}
                            data = {
                                'model': model,
                                'stream': stream,
                                'metadata': metadata,
                                'messages': [{'role': 'user', 'content': 'Hello'}],
                            }
                            before = fetch.await_count
                            result = await openai.generate_chat_completion(request, data, user, key_pool_turn=turn)
                            self.assertEqual(fetch.await_count, before)
                            self.assertEqual(openai.post_model_request.await_args.args[2], url)
                            self.assertEqual(
                                requests[-1], ('/v1/responses' if api_type else '/v1/chat/completions', 'Bearer api-1')
                            )
                            emitter = AsyncMock()
                            ctx = {
                                'request': request,
                                'user': user,
                                'metadata': metadata,
                                'form_data': data,
                                'model': available[model],
                                'events': [],
                                'event_emitter': emitter,
                                'event_caller': None,
                                'key_pool_turn': turn,
                            }
                            await middleware.process_chat_response(result, ctx)
                            await self.usage.refreshes[self.usage.key(key)].task
                            self.assertEqual(fetch.await_count, before + 1)
                            self.assertTrue(any(call.args[0]['data'].get('done') for call in emitter.await_args_list))

                    # Generic passthrough to the completion route uses the existing direct credential.
                    await openai.chat_completions(request, {**data, 'stream': False}, user)
                    self.assertEqual(requests[-1][1], 'Bearer direct-key')

            runtime = (True, [custom_url], ['direct-key'], {'0': {'key_pool_id': str(config.id)}})
            with patch.object(openai, 'get_openai_runtime_config', AsyncMock(return_value=runtime)):
                await openai.get_all_models_responses(request, user)
            self.assertEqual(requests[-1], ('/v1/models', 'Bearer protected-fixture'))
            await openai.verify_provider_key(request, user, custom_url, key.api_key, openai.key_pool_auth({}))
            self.assertEqual(requests[-1], ('/v1/models', 'Bearer api-1'))

    async def test_intermediate_and_failed_replies_do_not_trigger_refresh(self):
        async def error_frames():
            yield 'data: {"type":"response.failed","response":{"error":{"message":"Fixture failure"}}}\n\n'
            yield 'data: [DONE]\n\n'

        turn = Mock()
        user = SimpleNamespace(id='fixture-owner', role='admin')
        metadata = {'chat_id': 'temporary:fixture', 'message_id': 'fixture-message', 'user_id': user.id}
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=None)), state=SimpleNamespace())
        ctx = {
            'request': request,
            'user': user,
            'metadata': metadata,
            'form_data': {'model': 'fixture', 'messages': [{'role': 'user', 'content': 'Hello'}]},
            'model': {},
            'events': [],
            'event_emitter': AsyncMock(),
            'event_caller': None,
            'key_pool_turn': turn,
        }
        with patch.multiple(
            middleware,
            ENABLE_FUNCTIONS=False,
            get_system_oauth_token=AsyncMock(return_value=None),
            log_model_usage=lambda *args: None,
            publish_chat_finished_event=AsyncMock(),
            outlet_filter_handler=AsyncMock(),
            background_tasks_handler=AsyncMock(),
        ):
            await middleware.process_chat_response(
                {'choices': [{'message': {'content': 'Calling a tool'}, 'finish_reason': 'tool_calls'}]}, ctx
            )
            await middleware.process_chat_response(
                StreamingResponse(error_frames(), media_type='text/event-stream'), ctx
            )
        turn.finished.assert_not_called()


@unittest.skipUnless(os.getenv('PACING_TEST_REDIS_URL'), 'Set PACING_TEST_REDIS_URL to a disposable Redis instance')
class RedisKeyPoolTests(unittest.IsolatedAsyncioTestCase):
    async def test_independent_workers_share_readings_and_pause(self):
        from redis.asyncio import Redis

        redis = Redis.from_url(os.environ['PACING_TEST_REDIS_URL'])
        self.addAsyncCleanup(redis.aclose)
        key = row(uuid4())
        a, b = pools.ProjectUsage(), pools.ProjectUsage()
        emit = AsyncMock()
        listener = pools.RefreshListener('fixture-owner', 'fixture-chat', emit)
        cache_key = a.key(key)
        for cache_entry in (cache_key, f'{cache_key}:refresh', f'{cache_key}:notified:{listener.user_id}'):
            self.addAsyncCleanup(redis.delete, cache_entry)

        async def failed(_key):
            await asyncio.sleep(0.2)
            raise pools.AdminAPIError(403, None)

        fetch = AsyncMock(side_effect=failed)
        with patch.object(pools, 'fetch_with_retries', fetch):
            await asyncio.gather(a.refresh(key, listener, redis), b.refresh(key, listener, redis))
            self.assertEqual(fetch.await_count, 1)
            self.assertIsNotNone((await b.snapshot(key, redis)).pause(datetime.now(UTC)))
            await b.refresh(key, listener, redis)
            self.assertEqual(fetch.await_count, 1)
        self.assertEqual([c.args[0]['type'] for c in emit.await_args_list].count('chat:api_key_pool:paused'), 1)
