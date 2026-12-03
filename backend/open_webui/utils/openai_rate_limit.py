"""Pace replayable model POSTs at the HTTP boundary, not the chat/tool workflow."""

import asyncio
import hashlib
import logging
import math
import random
import re
from email.utils import parsedate_to_datetime
from time import monotonic, time

from fastapi import HTTPException
from open_webui.env import (
    ENABLE_OPENAI_RATE_LIMIT_HANDLING,
    OPENAI_RATE_LIMIT_MAX_RETRIES,
    OPENAI_RATE_LIMIT_MAX_WAIT,
    OPENAI_RATE_LIMIT_RPM,
    REDIS_KEY_PREFIX,
)
from open_webui.utils.json_codec import JSONCodec
from open_webui.utils.provider_pacing import DelayGate

log = logging.getLogger(__name__)
_gate = DelayGate()
_BUDGETS = ('requests', 'tokens', 'project-tokens')
_HINT_HEADERS = {'retry-after', 'retry-after-ms'} | {
    f'x-ratelimit-{field}-{budget}' for field in ('limit', 'remaining', 'reset') for budget in _BUDGETS
}
_DURATION_PART = re.compile(r'(\d+(?:\.\d+)?)(ms|s|m|h|d)')
_SECONDS = {'ms': 0.001, 's': 1, 'm': 60, 'h': 3600, 'd': 86400}


def rate_limit_headers(headers) -> dict:
    return {k: v for k, v in headers.items() if k.lower() in _HINT_HEADERS}


def _bucket(base_url, headers):
    # Aliases of the same URL and effective credentials must share admission. Never
    # store credentials, user identity, prompts or provider URLs in Redis keys/logs.
    headers = {k.lower(): v for k, v in headers.items()}
    identity = [
        base_url.rstrip('/'),
        *(headers.get(k) for k in ('authorization', 'api-key', 'openai-organization', 'openai-project')),
    ]
    digest = hashlib.sha256(JSONCodec.dumps(identity).encode()).hexdigest()
    return f'{REDIS_KEY_PREFIX}:openai:pacing:{digest}'


def _number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) and n >= 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def _retry_after(headers):
    value = headers.get('retry-after')
    seconds = _number(value)
    if value and seconds is None:
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is not None:
                seconds = max(0, date.timestamp() - time())
        except (ValueError, TypeError, OverflowError, OSError):
            pass
    ms = _number(headers.get('retry-after-ms'))
    hints = [v for v in (seconds, None if ms is None else ms / 1000) if v is not None]
    return max(hints, default=None)


def _reset_seconds(value):
    # OpenAI uses compound durations (e.g. '6m0s' or '250ms'). Some compatible
    # servers send seconds. Do not mistake a partial match for a valid hint.
    numeric = _number(value)
    if numeric is not None:
        return numeric
    parts = _DURATION_PART.findall(value)
    if parts and ''.join(n + unit for n, unit in parts) == value:
        return sum(float(n) * _SECONDS[unit] for n, unit in parts)
    return 0


def _exhausted_delay(headers):
    delay = 0
    for budget in _BUDGETS:
        if _number(headers.get(f'x-ratelimit-remaining-{budget}')) == 0:
            reset = _reset_seconds(headers.get(f'x-ratelimit-reset-{budget}', ''))
            if reset:
                log.debug('OpenAI-compatible %s budget exhausted; reset in %.3fs', budget, reset)
                delay = max(delay, reset)
    return delay


async def _temporary_429(response):
    if response.headers.get('x-should-retry', '').lower() == 'false':
        return False
    # read() caches the error body on aiohttp's response; the router can still
    # forward the original error. Never inspect a stream or a successful body.
    body = await response.read()
    try:
        data = JSONCodec.loads(body)
    except (ValueError, UnicodeError, RecursionError):
        data = None
    error = data.get('error', data) if isinstance(data, dict) else data
    if isinstance(error, dict):
        markers = [str(error.get(k, '')).lower() for k in ('code', 'type', 'message')]
    else:
        markers = [body[:4096].decode('utf-8', errors='replace').lower()]
    return not any(
        word in marker
        for marker in markers
        for word in (
            'insufficient_quota',
            'billing',
            'current quota',
            'insufficient credit',
            'spend limit',
            'spend_limit_exceeded',
            'credit_balance_exhausted',
            'organization_usage_limit_exceeded',
        )
    )


async def _admit(bucket, redis, interval, deadline):
    while True:
        wait = await _gate.wait_time(bucket, interval, redis)
        if not wait:
            return 0
        if monotonic() + wait > deadline:
            return wait
        # Recheck when woken: another caller may take the slot or extend the cooldown.
        jitter = min(random.uniform(0, 0.25), max(0, deadline - monotonic() - wait))
        await asyncio.sleep(wait + jitter)


async def post_model_request(session, request, base_url, *, enabled=True, **kwargs):
    """Return the final response (owned by the router); never replay transport failures."""
    if not enabled or not ENABLE_OPENAI_RATE_LIMIT_HANDLING:
        return await session.request('POST', **kwargs)

    bucket = _bucket(base_url, kwargs['headers'])
    redis = getattr(request.app.state, 'redis', None)
    interval = 60 / OPENAI_RATE_LIMIT_RPM if OPENAI_RATE_LIMIT_RPM else 0
    deadline = monotonic() + OPENAI_RATE_LIMIT_MAX_WAIT
    wait = await _admit(bucket, redis, interval, deadline)
    if wait:
        raise HTTPException(429, 'Provider rate limit: try again later.', headers={'Retry-After': str(math.ceil(wait))})

    for attempt in range(OPENAI_RATE_LIMIT_MAX_RETRIES + 1):
        response = await session.request('POST', **kwargs)
        try:
            if response.status < 400:
                reset = _exhausted_delay(response.headers)
                if reset:
                    await _gate.defer(bucket, reset, redis)
                return response
            if response.status != 429 or 'text/event-stream' in response.headers.get('Content-Type', '').lower():
                return response
            if not await _temporary_429(response):
                return response

            hint = _retry_after(response.headers)
            # A hint is a floor, not something to truncate to our wait budget.
            backoff = random.uniform(0.5, 1) * 2**attempt if hint is None else hint
            delay = max(backoff, _exhausted_delay(response.headers))
            await _gate.defer(bucket, delay, redis)
            if attempt == OPENAI_RATE_LIMIT_MAX_RETRIES or monotonic() + delay > deadline:
                return response
            log.debug('Transient provider 429; retry %d eligible in %.3fs', attempt + 1, delay)
            if await _admit(bucket, redis, interval, deadline) or monotonic() >= deadline:
                return response  # Preserve the provider's last 429 when admission expires.
        except BaseException:
            response.close()
            raise
        response.close()
