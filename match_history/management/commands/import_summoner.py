from django.core.management.base import BaseCommand, CommandError
from riotwatcher import ApiError

from match_history.util.populate_data import MatchManager, SummonerManager


class Command(BaseCommand):
    help = "Import a summoner's full ARAM match history without Celery, e.g. `import_summoner kittykatmarco na1`"

    def add_arguments(self, parser):
        parser.add_argument("game_name")
        parser.add_argument("tag")

    def handle(self, *args, game_name, tag, **options):
        try:
            summoner = SummonerManager("americas", "na1").create_summoner(game_name, tag)
        except ApiError as err:
            raise CommandError(f"Could not find {game_name}#{tag}: {err}")
        try:
            MatchManager("americas", "na1", summoner).process_matches()
        finally:
            type(summoner).objects.filter(pk=summoner.pk).update(being_parsed=False)
        self.stdout.write(self.style.SUCCESS(f"Imported {summoner.get_full_name()}"))
