import logging

import requests
from django.core.cache import cache

logger = logging.getLogger(__name__)

VERSIONS_URL = "https://ddragon.leagueoflegends.com/api/versions.json"
CACHE_KEY = "PATCH"
CACHE_TIMEOUT = 60 * 60 * 24 * 30  # 30 days; populate_assets refreshes it on every deploy
FALLBACK_TIMEOUT = 60 * 5  # retry the lookup after 5 minutes when it failed
FALLBACK_PATCH = "16.24.1"


def get_patch():
    """Return the newest Data Dragon version, or None if it can't be fetched."""
    try:
        response = requests.get(VERSIONS_URL, timeout=5)
        response.raise_for_status()
        return response.json()[0]
    except (requests.RequestException, ValueError, IndexError, KeyError) as err:
        logger.warning("Could not fetch current patch: %s", err)
        return None


def refresh_patch():
    """Fetch the newest patch and store it in the cache. Returns it, or None."""
    patch = get_patch()
    if patch:
        cache.set(CACHE_KEY, patch, timeout=CACHE_TIMEOUT)
    return patch


def get_current_patch():
    """Return the cached patch, fetching it on a cache miss and falling back to a fixed version."""
    patch = cache.get(CACHE_KEY)
    if patch:
        return patch
    patch = refresh_patch()
    if patch:
        return patch
    cache.set(CACHE_KEY, FALLBACK_PATCH, timeout=FALLBACK_TIMEOUT)
    return FALLBACK_PATCH
