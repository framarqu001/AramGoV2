import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone as dt_timezone

from django.conf import settings
from django.db import transaction
from riotwatcher import LolWatcher, RiotWatcher, ApiError

from match_history.models import (
    AccountStats, Champion, ChampionStatsPatch, Item, Match, Participant, ProfileIcon, Rune, Summoner,
    SummonerChampionStats, SummonerSpell,
)

logger = logging.getLogger(__name__)

QUEUE = 450  # ARAM
COUNT = 100
SNOWBALL_SPELL_ID = 32  # Mark / Dash


def normalize(value: str) -> str:
    return (value or "").replace(" ", "").lower()


class SummonerManager:
    def __init__(self, platform=None, region=None):
        self._lolWatcher = LolWatcher(settings.RIOT_API_KEY)
        self._riotWatcher = RiotWatcher(settings.RIOT_API_KEY)
        self._platform = platform
        self._region = region

    def _get_puid(self, summoner_name, tag):
        return self._riotWatcher.account.by_riot_id(self._platform, summoner_name, tag)

    def _get_account_info(self, puid):
        return self._lolWatcher.summoner.by_puuid(self._region, puid)

    def create_summoner(self, summoner_name, tag):
        """Look the player up on Riot's servers and create (or refresh) their Summoner row.

        Raises ApiError if the player can't be found.
        """
        account_names = self._get_puid(summoner_name, tag)
        account_info = self._get_account_info(account_names["puuid"])
        icon = ProfileIcon.objects.filter(profile_id=str(account_info["profileIconId"])).first()
        summoner, _ = Summoner.objects.update_or_create(
            puuid=account_info["puuid"],
            defaults={
                'game_name': account_names["gameName"],
                'normalized_game_name': normalize(account_names["gameName"]),
                'tag_line': account_names["tagLine"],
                'normalized_tag_line': normalize(account_names["tagLine"]),
                'summoner_level': account_info["summonerLevel"],
                'profile_icon': icon,
                'being_parsed': True,
            }
        )
        return summoner


def _convert_stamp(unix_timestamp_ms):
    """Convert a Riot millisecond timestamp to an aware UTC datetime."""
    return datetime.fromtimestamp(unix_timestamp_ms / 1000, tz=dt_timezone.utc)


class MatchManager:
    def __init__(self, platform, region, summoner: Summoner):
        self._watcher = LolWatcher(settings.RIOT_API_KEY)
        self._platform = platform
        self._region = region
        self._summoner = summoner
        self._matches = []
        self._processed_matches = 0
        self._lookups = None
        self._icons = {}

    # ------------------------------------------------------------------ static data lookups
    def _load_lookups(self):
        """Load champions, items, spells and runes once per task instead of querying per participant."""
        if self._lookups is None:
            self._lookups = {
                "champions": {c.champion_id.lower(): c for c in Champion.objects.all()},
                "items": {str(i.item_id): i for i in Item.objects.all()},
                "spells": {s.spell_id: s for s in SummonerSpell.objects.all()},
                "runes": {r.rune_id: r for r in Rune.objects.all()},
            }
        return self._lookups

    def _icon(self, icon_id):
        key = str(icon_id)
        if key not in self._icons:
            self._icons[key] = ProfileIcon.objects.filter(profile_id=key).first()
        return self._icons[key]

    # ------------------------------------------------------------------ Riot API
    def _get_all(self):
        match_list = []
        start = 0
        try:
            while True:
                new_matches = self._watcher.match.matchlist_by_puuid(
                    self._region, self._summoner.puuid, queue=QUEUE, count=COUNT, start=start)
                match_list += new_matches
                if len(new_matches) != COUNT:
                    break
                start += COUNT
        except ApiError as err:
            logger.error("Could not fetch match list for %s: %s", self._summoner.puuid, err)
            return None
        return match_list

    def _get_20(self):
        try:
            return self._watcher.match.matchlist_by_puuid(
                self._region, self._summoner.puuid, queue=QUEUE, count=20, start=0)
        except ApiError as err:
            logger.error("Could not fetch recent matches for %s: %s", self._summoner.puuid, err)
            return None

    def _get_match_info(self, match_id):
        try:
            return self._watcher.match.by_id(self._region, match_id)
        except ApiError as err:
            logger.warning("Error fetching match %s: %s", match_id, err)
            return None

    def _fetch_matches_parallel(self, match_ids, max_workers=8):
        """Fetch match details in parallel, then retry any that failed once, one at a time."""
        results = {}
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {executor.submit(self._get_match_info, mid): mid for mid in match_ids}
            for future in as_completed(futures):
                match_id = futures[future]
                try:
                    data = future.result()
                except Exception:
                    logger.exception("Error fetching match %s", match_id)
                    continue
                if data:
                    results[match_id] = data

        for match_id in match_ids:
            if match_id not in results:
                data = self._get_match_info(match_id)
                if data:
                    results[match_id] = data
        return results

    # ------------------------------------------------------------------ saving
    def _create_match(self, match_id: str, match_info: dict, new=False):
        winner = Match.BLUE_TEAM if match_info["teams"][0]["win"] is True else Match.RED_TEAM
        return Match.objects.update_or_create(
            match_id=match_id,
            defaults={
                "game_start": _convert_stamp(match_info["gameStartTimestamp"]),
                "game_duration": match_info["gameDuration"],
                "game_mode": match_info["gameMode"],
                "game_version": match_info["gameVersion"],
                "winner": winner,
                "new_match": new,
            }
        )

    def create_summoner_match(self, info_dict, game_creation):
        existing = Summoner.objects.filter(puuid=info_dict["puuid"]).first()
        if existing and existing.last_updated and game_creation < existing.last_updated:
            return existing
        # being_parsed is deliberately left alone: it belongs to whichever import task owns that summoner.
        summoner, _ = Summoner.objects.update_or_create(
            puuid=info_dict["puuid"],
            defaults={
                'game_name': info_dict.get("riotIdGameName", ""),
                'normalized_game_name': normalize(info_dict.get("riotIdGameName", "")),
                'summoner_name': info_dict.get("summonerName", ""),
                'tag_line': info_dict.get("riotIdTagline", ""),
                'normalized_tag_line': normalize(info_dict.get("riotIdTagline", "")),
                'summoner_level': info_dict.get("summonerLevel"),
                'profile_icon': self._icon(info_dict.get("profileIcon")),
                'last_updated': game_creation,
            }
        )
        return summoner

    def _items_for(self, participant_data):
        """Map Riot's item0..item5 onto the model's item1..item6 fields."""
        items = self._load_lookups()["items"]
        return {
            f"item{slot + 1}": items.get(str(participant_data.get(f"item{slot}", 0)))
            for slot in range(6)
        }

    def _increment_models(self, participant, match, snowballs):
        year = match.game_start.year

        summoner_champ_stats, _ = SummonerChampionStats.objects.get_or_create(
            summoner=participant.summoner, champion=participant.champion, year=year)
        summoner_champ_stats.update_stats(participant, match)

        account_stats, _ = AccountStats.objects.get_or_create(summoner=participant.summoner, year=year)
        account_stats.update_stats(participant, snowballs)

        champ_stats_patch, _ = ChampionStatsPatch.objects.get_or_create(
            champion=participant.champion, patch=match.get_patch())
        champ_stats_patch.update_stats(participant)

    def _create_participants(self, match_info: dict, match: Match):
        lookups = self._load_lookups()
        for participant_data in match_info["info"]["participants"]:
            champion = lookups["champions"].get(participant_data["championName"].lower())
            if champion is None:
                logger.warning("Champion %s not in DB, skipping participant (run populate_assets)",
                               participant_data["championName"])
                continue
            summoner = self.create_summoner_match(participant_data, match.game_start)

            perks = participant_data.get("perks", {}).get("styles", [])
            rune1 = rune2 = None
            if len(perks) > 0 and perks[0].get("selections"):
                rune1 = lookups["runes"].get(perks[0]["selections"][0]["perk"])
            if len(perks) > 1:
                rune2 = lookups["runes"].get(perks[1]["style"])

            spell1 = lookups["spells"].get(participant_data["summoner1Id"])
            spell2 = lookups["spells"].get(participant_data["summoner2Id"])

            participant, _ = Participant.objects.update_or_create(
                match=match,
                summoner=summoner,
                champion=champion,
                defaults={
                    "kills": participant_data["kills"],
                    "deaths": participant_data["deaths"],
                    "assists": participant_data["assists"],
                    "creep_score": participant_data["totalMinionsKilled"],
                    "team": participant_data["teamId"],
                    "win": participant_data["win"] is True,
                    "game_name": participant_data.get("riotIdGameName") or participant_data.get("summonerName", ""),
                    "spell1": spell1,
                    "spell2": spell2,
                    "rune1": rune1,
                    "rune2": rune2,
                    **self._items_for(participant_data),
                }
            )

            snowballs_thrown = 0
            if participant_data["summoner1Id"] == SNOWBALL_SPELL_ID:
                snowballs_thrown = participant_data.get("summoner1Casts", 0)
            elif participant_data["summoner2Id"] == SNOWBALL_SPELL_ID:
                snowballs_thrown = participant_data.get("summoner2Casts", 0)
            snowball_hits = participant_data.get("challenges", {}).get('snowballsHit', 0)

            self._increment_models(participant, match, (snowball_hits, snowballs_thrown))

    def _save_match(self, match_id, match_info, new=False):
        """Save one match and its stats. Returns True if it was new.

        Stats are only counted when this call created the match, so two tasks that race on the
        same match can't count it twice.
        """
        with transaction.atomic():
            match, created = self._create_match(match_id, match_info["info"], new=new)
            if created:
                self._create_participants(match_info, match)
        return created

    def _set_progress(self, **fields):
        # update() instead of save() so we never overwrite name/icon changes written meanwhile.
        Summoner.objects.filter(pk=self._summoner.pk).update(**fields)
        for name, value in fields.items():
            setattr(self._summoner, name, value)

    # ------------------------------------------------------------------ entry points
    def process_matches(self, progress_recorder=None):
        self._matches = self._get_all()
        if not self._matches:
            return

        total_matches = len(self._matches)
        existing = set(Match.objects.filter(match_id__in=self._matches).values_list('match_id', flat=True))
        new_match_ids = [m for m in self._matches if m not in existing]
        parsed = len(existing)
        self._set_progress(being_parsed=True, total_matches=total_matches, parsed_matches=parsed)

        batch_size = 20
        for batch_start in range(0, len(new_match_ids), batch_size):
            batch = new_match_ids[batch_start:batch_start + batch_size]
            match_data = self._fetch_matches_parallel(batch)

            for match_id in batch:
                if match_id in match_data:
                    try:
                        self._save_match(match_id, match_data[match_id])
                    except Exception:
                        logger.exception("Could not save match %s", match_id)
                else:
                    logger.warning("Giving up on match %s after retry", match_id)
                parsed += 1
                self._processed_matches += 1
                if progress_recorder:
                    progress_recorder.set_progress(parsed, total_matches, description="matches processed")

            self._set_progress(parsed_matches=parsed)

        if progress_recorder:
            progress_recorder.set_progress(total_matches, total_matches, description="matches processed")
        self._set_progress(being_parsed=False, parsed_matches=parsed)

    def last_20(self, progress_recorder=None):
        self._matches = self._get_20()
        if not self._matches:
            return

        existing = set(Match.objects.filter(match_id__in=self._matches).values_list('match_id', flat=True))
        new_match_ids = [m for m in self._matches if m not in existing]
        total = len(new_match_ids)
        match_data = self._fetch_matches_parallel(new_match_ids)

        for i, match_id in enumerate(new_match_ids, start=1):
            if match_id in match_data:
                try:
                    self._save_match(match_id, match_data[match_id], new=True)
                except Exception:
                    logger.exception("Could not save match %s", match_id)
            if progress_recorder:
                progress_recorder.set_progress(i, total, description="matches processed")
