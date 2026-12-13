"""Riot API calls with retries, so a blip or a rate limit doesn't fail a whole import."""
import logging
import time

import requests
from django.conf import settings
from django.core.cache import cache
from riotwatcher import ApiError

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 4
MAX_WAIT_SECONDS = 120
REQUEST_TIMEOUT_SECONDS = 10


class RiotAuthError(Exception):
    """RIOT_API_KEY is missing, expired or not allowed: retrying won't help."""


class RiotBusy(Exception):
    """Our shared request budget is used up and the caller asked not to wait."""


def acquire(block=True, sleep=time.sleep):
    """Take one request from the budget shared by every web and Celery process (counters live in Redis).

    RIOT_RATE_LIMITS is a list of (requests, seconds) windows, a bit under the API key's limits so
    retries never push us over. Blocks until a slot is free unless block=False.
    """
    limits = settings.RIOT_RATE_LIMITS
    while limits:
        now = time.time()
        wait = 0.0
        for max_requests, window in limits:
            bucket = int(now // window)
            key = f"riot-rl-{window}-{bucket}"
            cache.add(key, 0, timeout=window + 1)
            try:
                used = cache.incr(key)
            except ValueError:  # expired between add() and incr()
                cache.add(key, 1, timeout=window + 1)
                used = 1
            if used > max_requests:
                wait = max(wait, (bucket + 1) * window - now)
        if wait <= 0:
            return
        if not block:
            raise RiotBusy(f"Riot request budget used up for {wait:.0f}s")
        sleep(min(wait + 0.05, MAX_WAIT_SECONDS))


def status_of(err):
    response = getattr(err, "response", None)
    return getattr(response, "status_code", None)


def _retry_after(err, attempt):
    response = getattr(err, "response", None)
    header = getattr(response, "headers", {}).get("Retry-After") if response is not None else None
    try:
        wait = float(header) if header else 2 ** attempt
    except (TypeError, ValueError):
        wait = 2 ** attempt
    return min(wait, MAX_WAIT_SECONDS)


def call_riot(fn, *args, attempts=MAX_ATTEMPTS, block=True, sleep=time.sleep, **kwargs):
    """Call a riotwatcher method, retrying rate limits (429), Riot outages (5xx) and network errors.

    404 and other client errors are raised straight away as ApiError. 401/403 raise RiotAuthError.
    With block=False (web requests) a used-up request budget raises RiotBusy instead of waiting.
    """
    for attempt in range(1, attempts + 1):
        acquire(block=block, sleep=sleep)
        try:
            return fn(*args, **kwargs)
        except ApiError as err:
            status = status_of(err)
            if status in (401, 403):
                raise RiotAuthError(f"Riot rejected RIOT_API_KEY ({status}); it is probably expired") from err
            transient = status == 429 or (status is not None and status >= 500)
            if not transient or attempt == attempts:
                raise
            wait = _retry_after(err, attempt)
            logger.warning("Riot API %s, retrying in %.0fs (attempt %d/%d)", status, wait, attempt, attempts)
            sleep(wait)
        except (requests.ConnectionError, requests.Timeout) as err:
            if attempt == attempts:
                raise
            wait = 2 ** attempt
            logger.warning("Riot API unreachable (%s), retrying in %ds (attempt %d/%d)", err, wait, attempt, attempts)
            sleep(wait)
