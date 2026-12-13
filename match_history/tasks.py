import logging

from celery import shared_task
from celery_progress.backend import ProgressRecorder

from match_history.models import Summoner
from match_history.util.populate_data import MatchManager

logger = logging.getLogger(__name__)


def _run(task, summoner_id, method_name):
    summoner = None
    try:
        summoner = Summoner.objects.get(puuid=summoner_id)
        match_builder = MatchManager("americas", "na1", summoner)
        getattr(match_builder, method_name)(progress_recorder=ProgressRecorder(task))
    except Summoner.DoesNotExist:
        logger.warning("Summoner with id %s does not exist", summoner_id)
    except Exception:
        logger.exception("%s failed for summoner %s", method_name, summoner_id)
        raise
    finally:
        if summoner is not None:
            Summoner.objects.filter(pk=summoner.pk).update(being_parsed=False)


@shared_task(bind=True)
def process_matches(self, summoner_id):
    """Import a summoner's full ARAM history."""
    _run(self, summoner_id, "process_matches")


@shared_task(bind=True)
def update_matches(self, summoner_id):
    """Import a summoner's 20 most recent ARAM games."""
    _run(self, summoner_id, "last_20")
