import logging
import time
from datetime import timedelta

from celery import shared_task
from celery_progress.backend import ProgressRecorder
from django.core.cache import cache
from django.core.management import call_command
from django.db import DatabaseError
from django.db.models import Q
from django.utils import timezone

from match_history.models import Summoner
from match_history.util.populate_data import MatchManager, PuuidInvalid, SummonerManager

logger = logging.getLogger(__name__)

UPDATE_COOLDOWN_SECONDS = 600
# Profiles viewed in the last week get their new games pulled in automatically every half hour.
ACTIVE_WINDOW = timedelta(days=7)
AUTO_REFRESH_AFTER = timedelta(minutes=30)
AUTO_REFRESH_BATCH = 50
# An import running longer than the hard task limit (1h) is dead; restart it, but give up after a few tries.
STUCK_AFTER = timedelta(minutes=70)
MAX_RECOVERY_ATTEMPTS = 3


def queue_update(puuid):
    """Queue a "last 20 games" refresh unless one ran in the last 10 minutes.

    Returns (task, None) when queued, or (None, seconds_left) while cooling down.
    The cooldown is keyed on the summoner alone, so it holds across browsers and the scheduler.
    """
    key = f'update-cooldown-{puuid}'
    now = time.time()
    if not cache.add(key, now, timeout=UPDATE_COOLDOWN_SECONDS):
        started = cache.get(key) or now
        return None, max(1, int(UPDATE_COOLDOWN_SECONDS - (now - started)))
    return update_matches.delay(puuid), None


def queue_full_import(summoner):
    summoner.being_parsed = True
    summoner.parse_started_at = timezone.now()
    task = process_matches.delay(summoner.puuid)
    summoner.task_id = task.task_id
    Summoner.objects.filter(pk=summoner.pk).update(
        being_parsed=True, parse_started_at=summoner.parse_started_at, task_id=task.task_id)
    return task


def _import(task, summoner, method_name):
    if method_name == "process_matches":
        Summoner.objects.filter(pk=summoner.pk).update(being_parsed=True, parse_started_at=timezone.now())
    match_builder = MatchManager("americas", "na1", summoner)
    return getattr(match_builder, method_name)(progress_recorder=ProgressRecorder(task))


def _run(task, summoner_id, method_name):
    from match_history.util import identity  # avoid an import cycle at module load

    summoner = None
    try:
        summoner = Summoner.objects.get(puuid=summoner_id)
        try:
            return _import(task, summoner, method_name)
        except PuuidInvalid:
            # Stored under an earlier API key: find the player's current puuid and carry on with it.
            logger.warning("puuid %s is from another API key; migrating %s", summoner.pk, summoner.get_full_name())
            summoner = identity.migrate_puuid(summoner)
            return _import(task, summoner, method_name)
    except Summoner.DoesNotExist:
        logger.warning("Summoner with id %s does not exist", summoner_id)
    except Exception:
        logger.exception("%s failed for summoner %s", method_name, summoner_id)
        raise
    finally:
        if summoner is not None and method_name == "process_matches":
            Summoner.objects.filter(pk=summoner.pk).update(being_parsed=False)


@shared_task(bind=True)
def process_matches(self, summoner_id):
    """Import a summoner's full ARAM history. Safe to re-run: games already saved are skipped."""
    _run(self, summoner_id, "process_matches")


@shared_task(bind=True)
def update_matches(self, summoner_id):
    """Import a summoner's 20 most recent ARAM games. Returns how many were new."""
    return len(_run(self, summoner_id, "last_20") or [])


# ---------------------------------------------------------------------- scheduled jobs (see CELERY_BEAT_SCHEDULE)
# During a deploy the worker can start before migrations finish; retry instead of failing.
SCHEDULED = dict(autoretry_for=(DatabaseError,), retry_backoff=30, retry_backoff_max=300, max_retries=6)


@shared_task(**SCHEDULED)
def refresh_active_summoners(batch=AUTO_REFRESH_BATCH):
    """Pull new games for recently viewed profiles so they're current before anyone clicks Update."""
    now = timezone.now()
    due = (Summoner.objects
           .filter(last_viewed__gte=now - ACTIVE_WINDOW, being_parsed=False)
           .filter(Q(last_refreshed__isnull=True) | Q(last_refreshed__lt=now - AUTO_REFRESH_AFTER))
           .order_by('last_refreshed')
           .values_list('puuid', flat=True)[:batch])
    queued = sum(1 for puuid in due if queue_update(puuid)[0] is not None)
    if queued:
        logger.info("Queued automatic refresh for %d summoners", queued)
    return queued


@shared_task(**SCHEDULED)
def recover_stuck_imports():
    """Restart full imports that died (worker crash, deploy, timeout), so profiles never stay stuck on "loading"."""
    cutoff = timezone.now() - STUCK_AFTER
    stuck = Summoner.objects.filter(being_parsed=True).filter(
        Q(parse_started_at__lt=cutoff) | Q(parse_started_at__isnull=True))
    restarted = gave_up = 0
    for summoner in stuck:
        attempts_key = f"recover-attempts-{summoner.puuid}"
        cache.add(attempts_key, 0, timeout=60 * 60 * 24)
        attempts = cache.incr(attempts_key)
        if attempts > MAX_RECOVERY_ATTEMPTS:
            Summoner.objects.filter(pk=summoner.pk).update(being_parsed=False)
            logger.error("Giving up on importing %s after %d attempts; showing what we have",
                         summoner.get_full_name(), MAX_RECOVERY_ATTEMPTS)
            gave_up += 1
            continue
        queue_full_import(summoner)
        restarted += 1
    if restarted or gave_up:
        logger.warning("Stuck imports: restarted %d, gave up on %d", restarted, gave_up)
    return restarted


@shared_task(**SCHEDULED)
def refresh_assets():
    """Load new champions/items/runes when Riot ships a patch."""
    call_command("populate_assets", if_changed=True)


NAME_REFRESH_BATCH = 30


@shared_task(**SCHEDULED)
def refresh_names(batch=NAME_REFRESH_BATCH):
    """Keep Riot IDs current for players people look at, and move old-key puuids to the current key."""
    from match_history.util import identity

    now = timezone.now()
    due = (Summoner.objects
           .filter(last_viewed__gte=now - ACTIVE_WINDOW, being_parsed=False)
           .filter(Q(name_checked_at__isnull=True) | Q(name_checked_at__lt=now - identity.NAME_RECHECK_AFTER))
           .order_by('name_checked_at')[:batch])
    manager = SummonerManager()
    refreshed = migrated = 0
    for summoner in due:
        try:
            identity.refresh_name(summoner, manager)
            refreshed += 1
        except PuuidInvalid:
            try:
                identity.migrate_puuid(summoner, manager)
                migrated += 1
            except identity.SummonerNotFound:
                logger.warning("Can't migrate %s: old-key puuid and their Riot ID changed too", summoner.pk)
        except identity.RiotUnavailable:
            logger.warning("Riot unavailable; stopping name refresh for this run")
            break
        except Exception:
            logger.exception("Name refresh failed for %s", summoner.pk)
    if refreshed or migrated:
        logger.info("Names refreshed: %d, puuids migrated: %d", refreshed, migrated)
    return refreshed + migrated
