import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic
from typing import Awaitable, Callable
from urllib.parse import quote
from uuid import uuid4

import aiohttp
from fastapi import HTTPException
from open_webui.env import AIOHTTP_CLIENT_SESSION_SSL, REDIS_KEY_PREFIX
from open_webui.models.openai_key_pools import PROTECTED, KeyPool, SharedKey, get_saved_assignment, set_saved_assignment
from open_webui.utils.chat_id import is_temporary_chat_id
from open_webui.utils.openai_rate_limit import _retry_after
from open_webui.utils.session_pool import get_session
from redis.exceptions import RedisError

log = logging.getLogger(__name__)

OPENAI_URL = 'https://api.openai.com/v1'
FRESH_SECONDS = 60
COOLDOWN_SECONDS = 3600
REFRESH_BUDGET = 15
LOW_MODELS = (
    'gpt-5.6-terra',
    'gpt-5.6-luna',
    'gpt-5.4-mini',
    'gpt-5.4-nano',
    'gpt-5.1-codex-mini',
    'gpt-5-mini',
    'gpt-5-nano',
    'gpt-4.1-mini',
    'gpt-4.1-nano',
    'gpt-4o-mini',
    'o4-mini',
    'o1-mini',
    'codex-mini-latest',
)
LOW_MODEL_PREFIXES = tuple(f'{model}-' for model in LOW_MODELS)


def is_low_model(model: str | None) -> bool:
    return bool(model and (model in LOW_MODELS or model.startswith(LOW_MODEL_PREFIXES)))


class AdminAPIError(Exception):
    def __init__(self, status: int, retry_after: float | None):
        self.status = status
        self.retry_after = retry_after

    @property
    def transient(self):
        return self.status in (408, 429) or 500 <= self.status < 600


async def admin_get(path: str, admin_key: str, params: dict | None = None) -> dict:
    session = await get_session()
    async with session.get(
        f'{OPENAI_URL}/organization/{path}',
        params=params,
        headers={'Authorization': f'Bearer {admin_key}'},
        ssl=AIOHTTP_CLIENT_SESSION_SSL,
        allow_redirects=False,
    ) as response:
        if response.status != 200:
            raise AdminAPIError(response.status, _retry_after(response.headers))
        return await response.json()


async def admin_pages(path: str, key: str, params: dict, cursor: str, next_field: str):
    seen = set()
    while True:
        page = await admin_get(path, key, params)
        for result in page['data']:
            yield result
        if not page['has_more']:
            return
        next_page = page.get(next_field)
        if not next_page or next_page in seen:
            raise ValueError('Invalid OpenAI Admin API pagination')
        seen.add(next_page)
        params = {**params, cursor: next_page}


async def list_active_projects(admin_key: str) -> list[dict]:
    projects = admin_pages('projects', admin_key, {'limit': 100, 'include_archived': 'false'}, 'after', 'last_id')
    return [
        {'id': project['id'], 'name': project['name']} async for project in projects if project['status'] == 'active'
    ]


async def verify_admin_project(admin_key: str, project_id: str):
    project = await admin_get(f'projects/{quote(project_id, safe="")}', admin_key)
    return project['id'] == project_id and project['status'] == 'active'


@dataclass(frozen=True)
class UsageReading:
    queried_at: datetime
    high: int
    low: int


async def fetch_usage(row: SharedKey, now: datetime) -> UsageReading:
    start = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    end = int(now.timestamp())
    high = low = 0
    if start < end:
        params = {
            'start_time': start,
            'end_time': end,
            'bucket_width': '1d',
            'project_ids[]': row.project_id,
            'group_by[]': 'model',
        }
        async for bucket in admin_pages('usage/completions', row.admin_key, params, 'page', 'next_page'):
            for result in bucket['results']:
                count = result['input_tokens'] + result['output_tokens']
                if is_low_model(result.get('model')):
                    low += count
                else:
                    high += count
    return UsageReading(now, high, low)


async def fetch_with_retries(row: SharedKey) -> UsageReading:
    deadline = monotonic() + REFRESH_BUDGET
    async with asyncio.timeout(REFRESH_BUDGET):
        for attempt in range(3):
            try:
                return await fetch_usage(row, datetime.now(UTC))
            except (AdminAPIError, aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, TimeoutError) as error:
                if attempt == 2 or (isinstance(error, AdminAPIError) and not error.transient):
                    raise
                remaining = deadline - monotonic()
                delay = 2**attempt
                if isinstance(error, AdminAPIError) and error.retry_after is not None:
                    if error.retry_after >= remaining:
                        raise
                    delay = error.retry_after
                if delay >= remaining:
                    raise
                await asyncio.sleep(delay)
    raise AssertionError('Usage retry loop ended without a result')


@dataclass(frozen=True)
class RefreshListener:
    user_id: str
    chat_id: str
    emit: Callable[[dict], Awaitable[None]] = field(compare=False)


@dataclass(frozen=True)
class UsageSnapshot:
    reading: UsageReading | None = None
    paused_until: float = 0

    def current(self, now: datetime) -> UsageReading | None:
        if self.reading and self.reading.queried_at.date() == now.date():
            return self.reading
        return None

    def pause(self, now: datetime) -> float | None:
        return self.paused_until if self.paused_until > now.timestamp() else None

    def fresh(self, now: datetime) -> UsageReading | None:
        reading = self.current(now)
        if reading and not self.paused_until and (now - reading.queried_at).total_seconds() < FRESH_SECONDS:
            return reading
        return None

    def encode(self) -> str:
        reading = self.reading
        return json.dumps(
            {
                'paused_until': self.paused_until,
                'reading': [reading.queried_at.timestamp(), reading.high, reading.low] if reading else None,
            }
        )

    @classmethod
    def decode(cls, value):
        data = json.loads(value)
        reading = data['reading']
        return cls(
            reading=UsageReading(datetime.fromtimestamp(reading[0], UTC), reading[1], reading[2]) if reading else None,
            paused_until=data['paused_until'],
        )


@dataclass
class UsageRefresh:
    listeners: dict[tuple[str, str], RefreshListener] = field(default_factory=dict)
    task: asyncio.Task | None = None
    latest_reply: datetime | None = None


class ProjectUsage:
    def __init__(self):
        self.snapshots: dict[str, UsageSnapshot] = {}
        self.refreshes: dict[str, UsageRefresh] = {}

    @staticmethod
    def key(row: SharedKey) -> str:
        identity = hashlib.sha256(json.dumps([row.project_id, row.admin_key]).encode()).hexdigest()
        return f'{REDIS_KEY_PREFIX}:openai:key-pool:{{{identity}}}'

    async def _snapshot(self, key: str, redis) -> UsageSnapshot:
        if redis is None:
            return self.snapshots.get(key, UsageSnapshot())
        value = await redis.get(key)
        return UsageSnapshot.decode(value) if value else UsageSnapshot()

    async def snapshot(self, row: SharedKey, redis) -> UsageSnapshot:
        try:
            return await self._snapshot(self.key(row), redis)
        except RedisError:
            log.warning('Could not load OpenAI key pool usage from Redis')
            return UsageSnapshot()

    async def _fetch(self, row: SharedKey, previous: UsageSnapshot) -> UsageSnapshot:
        try:
            return UsageSnapshot(reading=await fetch_with_retries(row))
        except Exception as error:
            reason = error.status if isinstance(error, AdminAPIError) else type(error).__name__
            log.warning('OpenAI key pool usage refresh paused (%s)', reason)
            return UsageSnapshot(previous.reading, datetime.now(UTC).timestamp() + COOLDOWN_SECONDS)

    async def _refresh_shared(self, row: SharedKey, key: str, redis) -> UsageSnapshot | None:
        previous = await self._snapshot(key, redis)
        if previous.pause(datetime.now(UTC)):
            return None
        lease = f'{key}:refresh'
        owner = uuid4().hex
        deadline = monotonic() + REFRESH_BUDGET + 1
        while not await redis.set(lease, owner, nx=True, ex=REFRESH_BUDGET + 1):
            if monotonic() >= deadline:
                return None
            await asyncio.sleep(0.1)
            snapshot = await self._snapshot(key, redis)
            if snapshot != previous:
                return snapshot

        # Another worker may have published a snapshot between our read and acquisition.
        snapshot = await self._snapshot(key, redis)
        if snapshot == previous:
            snapshot = await self._fetch(row, previous)
        published = await redis.eval(
            "if redis.call('get', KEYS[1]) ~= ARGV[1] then return 0 end "
            "redis.call('set', KEYS[2], ARGV[2], 'EX', 172800); redis.call('del', KEYS[1]); return 1",
            2,
            lease,
            key,
            owner,
            snapshot.encode(),
        )
        return snapshot if published else None

    async def _refresh(self, row: SharedKey, key: str, refresh: UsageRefresh, redis):
        try:
            if redis is None:
                snapshot = await self._fetch(row, await self._snapshot(key, None))
                self.snapshots[key] = snapshot
            else:
                snapshot = await self._refresh_shared(row, key, redis)
        except RedisError:
            log.warning('Could not coordinate OpenAI key pool usage refresh in Redis')
            snapshot = None
        finally:
            self.refreshes.pop(key, None)

        if snapshot is None:
            return
        if (
            not snapshot.paused_until
            and snapshot.reading
            and refresh.latest_reply
            and snapshot.reading.queried_at < refresh.latest_reply
        ):
            # Replies that arrived during the query belong to the next snapshot.
            followup = UsageRefresh(listeners=refresh.listeners.copy(), latest_reply=refresh.latest_reply)
            followup.task = asyncio.create_task(self._refresh(row, key, followup, redis))
            self.refreshes[key] = followup

        pause = snapshot.pause(datetime.now(UTC))
        notified_users = set()
        for listener in refresh.listeners.values():
            try:
                await listener.emit({'type': 'chat:api_key_pool:updated'})
                if pause and listener.user_id not in notified_users:
                    notified_users.add(listener.user_id)
                    if redis is None or await redis.set(
                        f'{key}:notified:{listener.user_id}', '1', nx=True, pxat=int(pause * 1000)
                    ):
                        await listener.emit({'type': 'chat:api_key_pool:paused'})
            except Exception:
                log.exception('Could not deliver OpenAI key pool status')

    def refresh(
        self, row: SharedKey, listener: RefreshListener | None, redis=None, *, after_reply: bool = False
    ) -> asyncio.Task | None:
        key = self.key(row)
        if redis is None and self.snapshots.get(key, UsageSnapshot()).pause(datetime.now(UTC)):
            return None
        refresh = self.refreshes.setdefault(key, UsageRefresh())
        if listener:
            refresh.listeners[(listener.user_id, listener.chat_id)] = listener
        if after_reply:
            refresh.latest_reply = datetime.now(UTC)
        if refresh.task is None:
            refresh.task = asyncio.create_task(self._refresh(row, key, refresh, redis))
        return refresh.task

    async def fresh_reading(self, row: SharedKey, listener: RefreshListener | None, redis) -> UsageReading | None:
        snapshot = await self.snapshot(row, redis)
        now = datetime.now(UTC)
        reading = snapshot.fresh(now)
        if reading is not None or snapshot.pause(now):
            return reading
        refresh = self.refresh(row, listener, redis)
        if refresh:
            await asyncio.shield(refresh)
        return (await self.snapshot(row, redis)).fresh(datetime.now(UTC))


project_usage = ProjectUsage()


async def get_assignment(redis, chat_id: str, pool_id: str) -> str | None:
    if is_temporary_chat_id(chat_id):
        from open_webui.utils.chat import get_temporary_chat

        session = await get_temporary_chat(redis, chat_id)
        return (session or {}).get('key_pool_assignments', {}).get(pool_id)
    return await get_saved_assignment(chat_id, pool_id)


async def set_assignment(redis, chat_id: str, pool_id: str, previous: str | None, row_id: str) -> bool:
    if is_temporary_chat_id(chat_id):
        from open_webui.utils.chat import set_temporary_key_assignment

        return await set_temporary_key_assignment(redis, chat_id, pool_id, previous, row_id)
    return await set_saved_assignment(chat_id, pool_id, previous, row_id)


@dataclass
class ChatKeyPoolTurn:
    chat_id: str
    redis: object
    listener: RefreshListener | None
    shared_key: SharedKey | None = None

    async def select(self, pool: KeyPool, model: str) -> str:
        pool_id = str(pool.id)
        rows = {str(row.id): row for row in pool.shared_keys}
        while True:
            previous = await get_assignment(self.redis, self.chat_id, pool_id)
            if previous == PROTECTED or previous in rows:
                row_id = previous
                break

            row_id = PROTECTED
            low = is_low_model(model)
            for row in pool.shared_keys:
                reading = await project_usage.fresh_reading(row, self.listener, self.redis)
                if reading and (reading.low < row.low_limit if low else reading.high < row.high_limit):
                    row_id = str(row.id)
                    break
            if await set_assignment(self.redis, self.chat_id, pool_id, previous, row_id):
                if self.listener:
                    try:
                        await self.listener.emit({'type': 'chat:api_key_pool:updated'})
                    except Exception:
                        log.exception('Could not deliver OpenAI key pool assignment')
                break

        self.shared_key = rows.get(row_id)
        return self.shared_key.api_key if self.shared_key else pool.protected_key

    def finished(self):
        if self.shared_key:
            project_usage.refresh(self.shared_key, self.listener, self.redis, after_reply=True)
            self.shared_key = None


async def get_pool_status(redis, chat_id: str, pool: KeyPool) -> dict:
    row_id = await get_assignment(redis, chat_id, str(pool.id)) if chat_id else None
    now = datetime.now(UTC)
    for position, row in enumerate(pool.shared_keys, 1):
        if row_id == str(row.id):
            state = await project_usage.snapshot(row, redis)
            current = state.current(now)
            return {
                'assignment': 'shared',
                'position': position,
                'high_used': current.high if current else None,
                'low_used': current.low if current else None,
                'high_limit': row.high_limit,
                'low_limit': row.low_limit,
                'stale': current is not None and state.fresh(now) is None,
                'paused_until': state.pause(now),
            }
    snapshots = await asyncio.gather(*(project_usage.snapshot(row, redis) for row in pool.shared_keys))
    pauses = [snapshot.pause(now) for snapshot in snapshots]
    return {
        'assignment': 'protected' if row_id == PROTECTED else 'unassigned',
        'paused_until': max((value for value in pauses if value is not None), default=None),
    }
