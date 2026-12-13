import logging

import requests
from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError

from AramGoV2.util.current_patch import get_current_patch, refresh_patch
from match_history.models import Champion, Item, ProfileIcon, Rune, SummonerSpell

logger = logging.getLogger(__name__)

DDRAGON = "https://ddragon.leagueoflegends.com/cdn/{patch}/data/en_US/{name}.json"
ASSETS_PATCH_KEY = "ASSETS_PATCH"


class Command(BaseCommand):
    help = "Load champions, items, profile icons, summoner spells and runes from Riot's Data Dragon"

    def add_arguments(self, parser):
        parser.add_argument("--if-changed", action="store_true",
                            help="Skip if this patch was already loaded and the tables aren't empty")

    def handle(self, *args, if_changed=False, **options):
        # Always look the patch up fresh so new champions and items appear.
        patch = refresh_patch() or get_current_patch()
        if if_changed and cache.get(ASSETS_PATCH_KEY) == patch and Champion.objects.exists():
            self.stdout.write(f"Assets already loaded for patch {patch}")
            return

        self.stdout.write(f"Loading assets for patch {patch}...")
        sections = [
            ("champion", self.populate_champions),
            ("item", self.populate_items),
            ("profileicon", self.populate_profileicons),
            ("summoner", self.populate_spells),
            ("runesReforged", self.populate_runes),
        ]
        failed = []
        for name, populate in sections:
            # One broken endpoint shouldn't stop the rest from loading.
            try:
                count = populate(self.fetch(DDRAGON.format(patch=patch, name=name)))
                self.stdout.write(f"  {name}: {count} rows")
            except (requests.RequestException, ValueError, KeyError) as err:
                logger.error("Loading %s failed: %s", name, err)
                failed.append(name)

        if failed:
            raise CommandError(f"Some assets failed to load: {', '.join(failed)}")
        cache.set(ASSETS_PATCH_KEY, patch, timeout=None)
        self.stdout.write(self.style.SUCCESS(f"Assets loaded for patch {patch}"))

    def fetch(self, url):
        response = requests.get(url, timeout=30)
        response.raise_for_status()
        return response.json()

    @staticmethod
    def upsert(model, rows, key, fields):
        """Insert or update all rows in a few statements instead of one query per row."""
        model.objects.bulk_create(rows, update_conflicts=True, unique_fields=[key], update_fields=fields,
                                  batch_size=500)
        return len(rows)

    def populate_champions(self, payload):
        rows = [Champion(champion_id=info["id"], name=info["name"], title=info["title"],
                         image_path=info["image"]["full"], splash_image_path=f"{info['id']}_0.jpg")
                for info in payload["data"].values()]
        return self.upsert(Champion, rows, "champion_id", ["name", "title", "image_path", "splash_image_path"])

    def populate_items(self, payload):
        rows = [Item(item_id=item_id, name=info["name"], image_path=info["image"]["full"])
                for item_id, info in payload["data"].items()]
        return self.upsert(Item, rows, "item_id", ["name", "image_path"])

    def populate_profileicons(self, payload):
        rows = [ProfileIcon(profile_id=icon_id, image_path=info["image"]["full"])
                for icon_id, info in payload["data"].items()]
        return self.upsert(ProfileIcon, rows, "profile_id", ["image_path"])

    def populate_spells(self, payload):
        rows = [SummonerSpell(spell_id=int(info["key"]), name=info["name"], image_path=info["image"]["full"])
                for info in payload["data"].values()]
        return self.upsert(SummonerSpell, rows, "spell_id", ["name", "image_path"])

    def populate_runes(self, payload):
        rows = {}
        for category in payload:
            rows[category["id"]] = Rune(rune_id=category["id"], name=category["name"], image_path=category["icon"])
            for slot in category["slots"]:
                for rune in slot["runes"]:
                    rows[rune["id"]] = Rune(rune_id=rune["id"], name=rune["name"], image_path=rune["icon"])
        return self.upsert(Rune, list(rows.values()), "rune_id", ["name", "image_path"])
