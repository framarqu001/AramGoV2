import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone as dt_timezone

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from riotwatcher import LolWatcher, RiotWatcher, ApiError

from match_history.models import (
    AccountStats, Champion, ChampionStatsPatch, Item, Match, Participant, ProfileIcon, Rune, Summoner,
    SummonerChampionStats, SummonerSpell,
)
from match_history.util.riot import REQUEST_TIMEOUT_SECONDS, RiotAuthError, call_riot, status_of

logger = logging.getLogger(__name__)

QUEUE = 450  # ARAM
COUNT = 100
SNOWBALL_SPELL_ID = 32  # Mark / Dash
ASSET_REFRESH_LOCK_SECONDS = 15 * 60


def normalize(value: str) -> str:
    return (value or "").replace(" ", "").lower()


class SummonerManager:
    def __init__(self, platform=None, region=None, attempts=None):
        self._lolWatcher = LolWatcher(settings.RIOT_API_KEY, timeout=REQUEST_TIMEOUT_SECONDS)
        self._riotWatcher = RiotWatcher(settings.RIOT_API_KEY, timeout=REQUEST_TIMEOUT_SECONDS)
        self._platform = platform
        self._region = region
        # Web requests pass attempts=1 so a visitor never waits on retries; background work retries.
        self._retry = {"attempts": attempts} if attempts else {}

    def _get_puid(self, summoner_name, tag):
        return call_riot(self._riotWatcher.account.by_riot_id, self._platform, summoner_name, tag, **self._retry)

    def _get_account_info(self, puid):
        return call_riot(self._lolWatcher.summoner.by_puuid, self._region, puid, **self._retry)

    def create_summoner(self, summoner_name, tag):
        """Look the player up on Riot's servers and create (or refresh) their Summoner row, marked for import.

        Raises ApiError if the player can't be found, RiotAuthError if the API key is bad.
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
                'parse_started_at': timezone.now(),
            }
        )
        return summoner


def _convert_stamp(unix_timestamp_ms):
    """Convert a Riot millisecond timestamp to an aware UTC datetime."""
    return datetime.fromtimestamp(unix_timestamp_ms / 1000, tz=dt_timezone.utc)


def increment(model, lookup, **deltas):
    """Add `deltas` to the row matching `lookup`, creating it if needed.

    Usually a single UPDATE; the database does the addition, so concurrent imports can't lose counts.
    """
    updates = {field: F(field) + value for field, value in deltas.items()}
    if model.objects.filter(**lookup).update(**updates):
        return
    try:
        with transaction.atomic():
            model.objects.create(**lookup, **deltas)
    except IntegrityError:  # another worker created it first
        model.objects.filter(**lookup).update(**updates)


def refresh_static_data():
    """Reload champions/items/spells/runes from Data Dragon, at most once per lock window across all workers."""
    if not cache.add("asset-refresh-lock", True, timeout=ASSET_REFRESH_LOCK_SECONDS):
        return False
    try:
        call_command("populate_assets")
        return True
    except Exception:
        logger.exception("Automatic asset refresh failed")
        return False


class MatchManager:
    def __init__(self, platform, region, summoner: Summoner):
        self._watcher = LolWatcher(settings.RIOT_API_KEY, timeout=REQUEST_TIMEOUT_SECONDS)
        self._platform = platform
        self._region = region
        self._summoner = summoner
        self._matches = []
        self._processed_matches = 0
        self._lookups = None
        self._icons = {}
        self._assets_refreshed = False

    # ------------------------------------------------------------------ static data lookups
    def _load_lookups(self, reload=False):
        """Load champions, items, spells and runes once per task instead of querying per participant."""
        if self._lookups is None or reload:
            self._lookups = {
                "champions": {c.champion_id.lower(): c for c in Champion.objects.all()},
                "items": {str(i.item_id): i for i in Item.objects.all()},
                "spells": {s.spell_id: s for s in SummonerSpell.objects.all()},
                "runes": {r.rune_id: r for r in Rune.objects.all()},
            }
        return self._lookups

    def _ensure_champions_known(self, players):
        """A new champion released since the last asset refresh: refresh once and reload, instead of dropping players."""
        lookups = self._load_lookups()
        missing = {p["championName"] for p in players if p["championName"].lower() not in lookups["champions"]}
        if missing and not self._assets_refreshed:
            self._assets_refreshed = True
            logger.info("Unknown champions %s; refreshing static data", sorted(missing))
            refresh_static_data()
            lookups = self._load_lookups(reload=True)
        return lookups

    def _icons_for(self, icon_ids):
        wanted = {str(i) for i in icon_ids if i is not None} - set(self._icons)
        if wanted:
            found = ProfileIcon.objects.in_bulk(list(wanted))
            for icon_id in wanted:
                self._icons[icon_id] = found.get(icon_id)
        return self._icons

    # ------------------------------------------------------------------ Riot API
    def _get_all(self):
        match_list = []
        start = 0
        try:
            while True:
                new_matches = call_riot(self._watcher.match.matchlist_by_puuid, self._region, self._summoner.puuid,
                                        queue=QUEUE, count=COUNT, start=start)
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
            return call_riot(self._watcher.match.matchlist_by_puuid, self._region, self._summoner.puuid,
                             queue=QUEUE, count=20, start=0)
        except ApiError as err:
            logger.error("Could not fetch recent matches for %s: %s", self._summoner.puuid, err)
            return None

    def _get_match_info(self, match_id):
        """Match details, or None if Riot can't give them. A bad API key is raised: every call would fail."""
        try:
            return call_riot(self._watcher.match.by_id, self._region, match_id)
        except RiotAuthError:
            raise
        except Exception as err:
            logger.warning("Error fetching match %s: %s (status %s)", match_id, err, status_of(err))
            return None

    def _fetch_matches_parallel(self, match_ids, max_workers=8):
        """Fetch match details in parallel, then retry any that failed once, one at a time."""
        results = {}
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {executor.submit(self._get_match_info, mid): mid for mid in match_ids}
            for future in as_completed(futures):
                data = future.result()  # _get_match_info only raises for a bad API key
                if data:
                    results[futures[future]] = data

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

    def _summoner_fields(self, info_dict, game_start, icons):
        return {
            'game_name': info_dict.get("riotIdGameName", ""),
            'normalized_game_name': normalize(info_dict.get("riotIdGameName", "")),
            'summoner_name': info_dict.get("summonerName", ""),
            'tag_line': info_dict.get("riotIdTagline", ""),
            'normalized_tag_line': normalize(info_dict.get("riotIdTagline", "")),
            'summoner_level': info_dict.get("summonerLevel"),
            'profile_icon': icons.get(str(info_dict.get("profileIcon"))),
            'last_updated': game_start,
        }

    def _upsert_summoners(self, players, game_start):
        """Create or refresh all ten players' Summoner rows in a handful of queries.

        A player's name and icon are only overwritten by a game newer than the one they came from.
        being_parsed is never touched here: it belongs to whichever import owns that summoner.
        """
        puuids = [p["puuid"] for p in players]
        existing = Summoner.objects.in_bulk(puuids)
        icons = self._icons_for(p.get("profileIcon") for p in players)

        to_create, to_update = [], []
        for player in players:
            fields = self._summoner_fields(player, game_start, icons)
            summoner = existing.get(player["puuid"])
            if summoner is None:
                to_create.append(Summoner(puuid=player["puuid"], **fields))
            elif summoner.last_updated is None or game_start >= summoner.last_updated:
                for name, value in fields.items():
                    setattr(summoner, name, value)
                to_update.append(summoner)

        if to_create:
            Summoner.objects.bulk_create(to_create, ignore_conflicts=True)
        if to_update:
            Summoner.objects.bulk_update(to_update, list(self._summoner_fields(players[0], game_start, icons)))
        return Summoner.objects.in_bulk(puuids)

    def _items_for(self, participant_data):
        """Map Riot's item0..item5 onto the model's item1..item6 fields."""
        items = self._load_lookups()["items"]
        return {
            f"item{slot + 1}": items.get(str(participant_data.get(f"item{slot}", 0)))
            for slot in range(6)
        }

    def _increment_models(self, participant, match, snowballs):
        year = match.game_start.year
        win, loss = int(participant.win), int(not participant.win)
        snowball_hits, snowballs_thrown = snowballs

        increment(SummonerChampionStats,
                  {"summoner_id": participant.summoner_id, "champion_id": participant.champion_id, "year": year},
                  total_played=1, duration_played=match.game_duration, total_creep_score=participant.creep_score,
                  total_wins=win, total_losses=loss, total_kills=participant.kills,
                  total_deaths=participant.deaths, total_assists=participant.assists)
        increment(AccountStats, {"summoner_id": participant.summoner_id, "year": year},
                  total_played=1, total_wins=win, total_losses=loss, total_kills=participant.kills,
                  total_deaths=participant.deaths, total_assists=participant.assists,
                  snowballs_thrown=snowballs_thrown, snowball_hits=snowball_hits)
        increment(ChampionStatsPatch, {"champion_id": participant.champion_id, "patch": match.get_patch()},
                  total_played=1, total_wins=win, total_losses=loss)

    def _create_participants(self, match_info: dict, match: Match):
        players = match_info["info"]["participants"]
        lookups = self._ensure_champions_known(players)
        summoners = self._upsert_summoners(players, match.game_start)

        rows = []
        for participant_data in players:
            champion = lookups["champions"].get(participant_data["championName"].lower())
            if champion is None:
                logger.warning("Champion %s still unknown after asset refresh, skipping participant",
                               participant_data["championName"])
                continue

            perks = participant_data.get("perks", {}).get("styles", [])
            rune1 = rune2 = None
            if len(perks) > 0 and perks[0].get("selections"):
                rune1 = lookups["runes"].get(perks[0]["selections"][0]["perk"])
            if len(perks) > 1:
                rune2 = lookups["runes"].get(perks[1]["style"])

            participant = Participant(
                match=match,
                summoner=summoners[participant_data["puuid"]],
                champion=champion,
                kills=participant_data["kills"],
                deaths=participant_data["deaths"],
                assists=participant_data["assists"],
                creep_score=participant_data["totalMinionsKilled"],
                team=participant_data["teamId"],
                win=participant_data["win"] is True,
                game_name=participant_data.get("riotIdGameName") or participant_data.get("summonerName", ""),
                spell1=lookups["spells"].get(participant_data["summoner1Id"]),
                spell2=lookups["spells"].get(participant_data["summoner2Id"]),
                rune1=rune1,
                rune2=rune2,
                **self._items_for(participant_data),
            )

            snowballs_thrown = 0
            if participant_data["summoner1Id"] == SNOWBALL_SPELL_ID:
                snowballs_thrown = participant_data.get("summoner1Casts", 0)
            elif participant_data["summoner2Id"] == SNOWBALL_SPELL_ID:
                snowballs_thrown = participant_data.get("summoner2Casts", 0)
            snowball_hits = participant_data.get("challenges", {}).get('snowballsHit', 0)
            rows.append((participant, (snowball_hits, snowballs_thrown)))

        Participant.objects.bulk_create([participant for participant, _ in rows])
        for participant, snowballs in rows:
            self._increment_models(participant, match, snowballs)

    def _save_match(self, match_id, match_info, new=False):
        """Save one match and its stats. Returns True if it was new.

        Stats are only counted when this call created the match, so two tasks that race on the
        same match (or a task redelivered after a crash) can't count it twice.
        """
        with transaction.atomic():
            match, created = self._create_match(match_id, match_info["info"], new=new)
            if created:
                self._create_participants(match_info, match)
        return created

    def _save_all(self, match_ids, match_data, new, on_progress=None):
        for match_id in match_ids:
            if match_id in match_data:
                try:
                    self._save_match(match_id, match_data[match_id], new=new)
                except (SoftTimeLimitExceeded, RiotAuthError):
                    raise
                except Exception:
                    logger.exception("Could not save match %s", match_id)
            else:
                logger.warning("Giving up on match %s after retry", match_id)
            if on_progress:
                on_progress()

    def _set_progress(self, **fields):
        # update() instead of save() so we never overwrite name/icon changes written meanwhile.
        Summoner.objects.filter(pk=self._summoner.pk).update(**fields)
        for name, value in fields.items():
            setattr(self._summoner, name, value)

    # ------------------------------------------------------------------ entry points
    def process_matches(self, progress_recorder=None):
        self._matches = self._get_all()
        if self._matches is None:
            return
        if not self._matches:  # no ARAM games at all
            self._set_progress(being_parsed=False, total_matches=0, parsed_matches=0, last_refreshed=timezone.now())
            return

        total_matches = len(self._matches)
        existing = set(Match.objects.filter(match_id__in=self._matches).values_list('match_id', flat=True))
        new_match_ids = [m for m in self._matches if m not in existing]
        parsed = len(existing)
        self._set_progress(being_parsed=True, total_matches=total_matches, parsed_matches=parsed)

        def tick():
            nonlocal parsed
            parsed += 1
            self._processed_matches += 1
            if progress_recorder:
                progress_recorder.set_progress(parsed, total_matches, description="matches processed")

        batch_size = 20
        for batch_start in range(0, len(new_match_ids), batch_size):
            batch = new_match_ids[batch_start:batch_start + batch_size]
            self._save_all(batch, self._fetch_matches_parallel(batch), new=False, on_progress=tick)
            self._set_progress(parsed_matches=parsed)

        if progress_recorder:
            progress_recorder.set_progress(total_matches, total_matches, description="matches processed")
        self._set_progress(being_parsed=False, parsed_matches=parsed, last_refreshed=timezone.now())

    def last_20(self, progress_recorder=None):
        self._matches = self._get_20()
        if self._matches is None:
            return

        existing = set(Match.objects.filter(match_id__in=self._matches).values_list('match_id', flat=True))
        new_match_ids = [m for m in self._matches if m not in existing]
        total = len(new_match_ids)
        done = 0

        def tick():
            nonlocal done
            done += 1
            if progress_recorder:
                progress_recorder.set_progress(done, total, description="matches processed")

        self._save_all(new_match_ids, self._fetch_matches_parallel(new_match_ids), new=True, on_progress=tick)
        self._set_progress(last_refreshed=timezone.now())
