"""Non-queuing provider pacing. Share one DelayGate per worker/event loop."""

from asyncio import timeout
from math import ceil
from time import monotonic

_MAX_SECONDS = 86_400
_MAX_KEYS = 4096

# Return the old remaining TTL for a try, or the resulting TTL for a defer.
# A try with duration zero observes an existing cooldown without creating one.
_GATE = """
local ttl = math.max(0, redis.call('PTTL', KEYS[1]))
local duration = tonumber(ARGV[1])
if ARGV[2] == 'defer' then
    if duration <= ttl then return ttl end
elseif ttl > 0 then
    return ttl
end
if duration > 0 then redis.call('SET', KEYS[1], '1', 'PX', duration) end
if ARGV[2] == 'defer' then return duration end
return 0
"""


def _millis(seconds: float) -> int:
    # Clamp before multiplying; negative durations and NaN impose no delay.
    return ceil(min(max(0.0, seconds), _MAX_SECONDS) * 1000)


class DelayGate:
    def __init__(self):
        self._until: dict[str, float] = {}
        self._next_sweep = 0.0

    def _remember(self, key: str, until: float, now: float) -> None:
        if now >= self._next_sweep:
            self._until = {k: end for k, end in self._until.items() if end > now}
            self._next_sweep = now + 60
        if until <= max(now, self._until.get(key, 0.0)):
            return
        if key not in self._until and len(self._until) >= _MAX_KEYS:
            del self._until[next(iter(self._until))]  # Bounded best-effort fallback.
        self._until[key] = until

    async def wait_time(self, key: str, interval: float, redis=None) -> float:
        """Try to admit now; a positive return is a retry delay, not a reservation."""
        ms = _millis(interval)
        now = monotonic()
        local = max(0.0, self._until.get(key, 0.0) - now)
        if redis is not None:
            try:
                # A still-active local cooldown (e.g. after an outage) forbids
                # admission, but Redis may know of a longer cooldown elsewhere.
                async with timeout(0.5):
                    ttl = await redis.eval(_GATE, 1, key, 0 if local else ms, 'try') / 1000
            except Exception:
                pass  # Never log client exceptions, which may contain credentials.
            else:
                wait = max(local, ttl)
                self._remember(key, now + (wait or ms / 1000), now)
                return wait

        # No await between the local check and update. Recheck after Redis I/O.
        now = monotonic()
        wait = max(0.0, self._until.get(key, 0.0) - now)
        if not wait:
            self._remember(key, now + ms / 1000, now)
        return wait

    async def defer(self, key: str, seconds: float, redis=None) -> None:
        """Extend a cooldown from now without shortening a longer one."""
        ms = _millis(seconds)
        if not ms:
            return
        now = monotonic()
        self._remember(key, now + ms / 1000, now)
        if redis is not None:
            try:
                async with timeout(0.5):
                    ttl = await redis.eval(_GATE, 1, key, ms, 'defer') / 1000
            except Exception:
                return  # Local cooldown is already in force.
            self._remember(key, now + ttl, now)
