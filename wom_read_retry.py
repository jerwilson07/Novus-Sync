"""Bounded retries for read-only WOM requests; never retry mutations here."""
import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import logging
import math
import aiohttp

log = logging.getLogger("novus.wom")
TRANSIENT = frozenset({429, 500, 502, 503, 504})
MAX_DELAY = 5.0

def retry_delay(status, headers):
    raw = headers.get("Retry-After")
    if raw:
        try:
            delay = float(raw)
        except ValueError:
            try:
                date = parsedate_to_datetime(raw)
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                delay = (date - datetime.now(timezone.utc)).total_seconds()
            except (ValueError, TypeError, OverflowError):
                return None
        if not math.isfinite(delay) or delay > MAX_DELAY:
            return None
        return max(0.5, delay)
    # An unspecified rate limit should defer to the caller's next scheduled pass.
    return None if status == 429 else 1.0

async def get_json(session, url, *, headers, params=None, timeout=30, raise_status=False):
    """At most two GET attempts; respect long/unknown rate limits by deferring."""
    for attempt in range(2):
        try:
            kwargs = {"headers": headers, "timeout": timeout}
            if params is not None:
                kwargs["params"] = params
            async with session.get(url, **kwargs) as response:
                status = response.status
                delay = retry_delay(status, response.headers) if status in TRANSIENT and attempt == 0 else None
                if delay is None:
                    if raise_status:
                        response.raise_for_status()
                    return status, await response.json() if 200 <= status < 300 else None
        except (aiohttp.ClientConnectionError, asyncio.TimeoutError):
            if attempt:
                raise
            delay = 1.0
        log.warning("Transient WOM GET failure; retrying once after %.1fs", delay)
        await asyncio.sleep(delay)
