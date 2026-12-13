"""JSON API for the React frontend (frontend/). Every view returns JSON; nginx serves the app itself.

    GET  /api/summoners/<name>-<tag>                 profile, stats, champions, teammates
    GET  /api/summoners/<name>-<tag>/matches?page=N  one page of match history
    POST /api/summoners/<puuid>/update               queue a refresh (returns a task id)
    GET  /api/tasks/<task_id>                        progress of an import or refresh
    GET  /api/champions                              champion win rates on the latest patch
    GET  /healthz                                    database and Redis health
"""
import logging
from collections import Counter

from celery.result import AsyncResult
from celery_progress.backend import Progress
from django.core.cache import cache
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.db import connection
from django.db.models import Prefetch
from django.http import Http404, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from AramGoV2.util.current_patch import get_current_patch
from match_history.models import (
    AccountStats, ChampionStatsPatch, Match, Participant, Summoner, SummonerChampionStats, patch_sort_key,
)
from match_history.tasks import AUTO_REFRESH_AFTER, queue_full_import, queue_update
from match_history.util import identity
from match_history.util.identity import RiotUnavailable, SummonerNotFound
from match_history.util.populate_data import normalize

logger = logging.getLogger(__name__)

MATCHES_PER_PAGE = 10
NOT_FOUND_CACHE_SECONDS = 60 * 60  # remember unknown Riot IDs so bots can't burn API quota
RIOT_DOWN_CACHE_SECONDS = 60  # after an auth/5xx error, stop calling Riot for a minute

# Per-IP limits on requests that cost Riot API calls or queue Celery work: (max requests, window seconds)
LOOKUP_RATE_LIMIT = (10, 60)
UPDATE_RATE_LIMIT = (5, 60)

# Riot IDs: game name 3-16 characters, tag 3-5. Allow some slack but refuse obvious junk.
MAX_GAME_NAME_LENGTH = 32
MAX_TAG_LENGTH = 8

NOT_FOUND_MESSAGE = "We couldn't find that player. Check the name and tag, for example Name#NA1."
BAD_ID_MESSAGE = "Enter a Riot ID with a tag, for example Name#NA1."
RIOT_DOWN_MESSAGE = "Riot's servers aren't responding right now. Please try again in a few minutes."
SLOW_DOWN_MESSAGE = "Too many searches. Please wait a minute and try again."

DDRAGON = "https://ddragon.leagueoflegends.com/cdn"


class RateLimited(Exception):
    pass


def _error(status, message, **extra):
    return JsonResponse({"error": message, **extra}, status=status)


def handler_not_found(request, exception=None):
    return _error(404, "Not found")


def handler_bad_request(request, exception=None):
    logger.warning("Bad request for %s: %r", request.path, exception)
    return _error(400, "Bad request")


def handler_server_error(request):
    return _error(500, "Something went wrong")


def _client_ip(request):
    # nginx is the only thing in front of Django and sets REMOTE_ADDR to the real client address.
    return request.META.get('REMOTE_ADDR', 'unknown')


def _over_rate_limit(request, bucket, limit):
    max_requests, window = limit
    key = f"ratelimit-{bucket}-{_client_ip(request)}"
    if cache.add(key, 1, timeout=window):
        return False
    try:
        count = cache.incr(key)
    except ValueError:  # expired between add() and incr()
        cache.set(key, 1, timeout=window)
        return False
    return count > max_requests


def _parse_riot_id(game_name, tag):
    """Normalize a Riot ID, or return None if it can't be a real one."""
    game_name, tag = normalize(game_name), normalize(tag)
    if not (0 < len(game_name) <= MAX_GAME_NAME_LENGTH and 0 < len(tag) <= MAX_TAG_LENGTH):
        return None
    if any(ch in game_name + tag for ch in '#/\\?%') or not tag.isalnum():
        return None
    return game_name, tag


def _lookup(request, game_name, tag):
    """(summoner, None) or (None, error response) for a Riot ID from the URL."""
    riot_id = _parse_riot_id(game_name, tag)
    if riot_id is None:
        return None, _error(400, BAD_ID_MESSAGE)
    try:
        return _find_summoner(request, *riot_id), None
    except SummonerNotFound:
        return None, _error(404, NOT_FOUND_MESSAGE)
    except RiotUnavailable:
        return None, _error(503, RIOT_DOWN_MESSAGE)
    except RateLimited:
        return None, _error(429, SLOW_DOWN_MESSAGE)


def _find_summoner(request, game_name, tag):
    """The player who owns this normalized Riot ID, starting a full import if we only know part of their games.

    Recently confirmed names are answered from the database. Otherwise Riot is asked (handling renames and
    API-key changes, see util/identity.py). If Riot can't be asked right now we fall back to what we have.
    Raises SummonerNotFound, RiotUnavailable or RateLimited.
    """
    summoner = identity.fresh_match(game_name, tag)
    if summoner is None:
        miss_key = f"summoner-miss-{game_name}-{tag}"
        if cache.get(miss_key):
            raise SummonerNotFound()
        known = identity.candidates_for(game_name, tag)
        riot_down = cache.get("riot-api-down")
        if riot_down or _over_rate_limit(request, "lookup", LOOKUP_RATE_LIMIT):
            if known:
                summoner = known[0]
            elif riot_down:
                raise RiotUnavailable()
            else:
                raise RateLimited()
        else:
            try:
                summoner = identity.resolve_riot_id(game_name, tag)
            except SummonerNotFound:
                logger.info("%s#%s not found on Riot servers", game_name, tag)
                cache.set(miss_key, True, timeout=NOT_FOUND_CACHE_SECONDS)
                raise
            except RiotUnavailable as err:
                # Expired key, rate limit or outage: stop asking for a minute.
                logger.error("Riot unavailable looking up %s#%s: %s", game_name, tag, err)
                cache.set("riot-api-down", True, timeout=RIOT_DOWN_CACHE_SECONDS)
                raise

    if not summoner.full_import_done and not summoner.being_parsed:
        queue_full_import(summoner)
    return summoner


def _note_profile_view(summoner):
    """Remember that this profile is being looked at, which keeps it on the automatic refresh schedule.
    If its games are more than 30 minutes old, start pulling new ones in the background right away."""
    now = timezone.now()
    if cache.add(f"viewed-{summoner.pk}", True, timeout=10 * 60):  # at most one write per 10 minutes
        Summoner.objects.filter(pk=summoner.pk).update(last_viewed=now)
    if summoner.last_refreshed is None or now - summoner.last_refreshed > AUTO_REFRESH_AFTER:
        queue_update(summoner.puuid)


# ---------------------------------------------------------------------------------------------------------------------
# Serialization. Image URLs are built here with one patch lookup per request (the model helpers look it up each call).

class Images:
    def __init__(self):
        self.patch = get_current_patch()

    def champion(self, champion):
        return f"{DDRAGON}/{self.patch}/img/champion/{champion.image_path}" if champion else None

    def item(self, item):
        return f"{DDRAGON}/{self.patch}/img/item/{item.image_path}" if item else None

    def spell(self, spell):
        return f"{DDRAGON}/{self.patch}/img/spell/{spell.image_path}" if spell else None

    def profile_icon(self, icon):
        return f"{DDRAGON}/{self.patch}/img/profileicon/{icon.image_path}" if icon else None

    @staticmethod
    def rune(rune):
        return f"{DDRAGON}/img/{rune.image_path}" if rune else None

    @staticmethod
    def splash(champion):
        return f"{DDRAGON}/img/champion/splash/{champion.splash_image_path}" if champion else None


def _riot_id(summoner):
    """Name, tag and the URL slug of a player (slug is None if we don't know their Riot ID)."""
    slug = None
    if summoner.normalized_game_name and summoner.normalized_tag_line:
        slug = f"{summoner.normalized_game_name}-{summoner.normalized_tag_line}"
    return {"gameName": summoner.game_name, "tagLine": summoner.tag_line, "slug": slug}


def _ratio(kills, deaths, assists):
    return round((kills + assists) / deaths, 2) if deaths else None  # None = perfect KDA


def _averages(stat):
    played = stat.total_played
    return {
        "games": played,
        "wins": stat.total_wins,
        "losses": stat.total_losses,
        "winrate": round(stat.total_wins / played * 100, 1),
        "kills": round(stat.total_kills / played, 1),
        "deaths": round(stat.total_deaths / played, 1),
        "assists": round(stat.total_assists / played, 1),
        "kda": _ratio(stat.total_kills, stat.total_deaths, stat.total_assists),
    }


def _summoner_card(summoner, images):
    return {
        "puuid": summoner.puuid,
        **_riot_id(summoner),
        "level": summoner.summoner_level,
        "profileIcon": images.profile_icon(summoner.profile_icon),
        "lastRefreshed": summoner.last_refreshed,
    }


def _participant(participant, match, images):
    minutes = match.game_duration / 60
    return {
        **_riot_id(participant.summoner),
        "gameName": participant.game_name or participant.summoner.game_name,
        "puuid": participant.summoner_id,
        "team": participant.team,
        "win": participant.win,
        "champion": {"id": participant.champion.champion_id, "name": participant.champion.name,
                     "icon": images.champion(participant.champion)},
        "kills": participant.kills,
        "deaths": participant.deaths,
        "assists": participant.assists,
        "kda": _ratio(participant.kills, participant.deaths, participant.assists),
        "cs": participant.creep_score,
        "csPerMin": round(participant.creep_score / minutes, 1) if minutes else 0,
        "spells": [images.spell(participant.spell1), images.spell(participant.spell2)],
        "runes": [images.rune(participant.rune1), images.rune(participant.rune2)],
        "items": [images.item(getattr(participant, f"item{slot}")) for slot in range(1, 7)],
    }


def _match_prefetch():
    return Prefetch('participants', queryset=Participant.objects.select_related(
        'summoner', 'champion', "spell1", "spell2", "rune1", "rune2", "item1", "item2", "item3",
        'item4', 'item5', 'item6').order_by('team', 'id'), to_attr='all_participants')


def _get_match_queryset(summoner):
    return Match.objects.filter(participants__summoner=summoner).prefetch_related(_match_prefetch())


def _build_matches(summoner, matches, images):
    """Serialize matches from the summoner's point of view. Matches without the summoner's own row
    (e.g. their champion wasn't in the DB yet) are skipped instead of breaking the page."""
    rows = []
    for match in matches:
        players = [_participant(p, match, images) for p in match.all_participants]
        me = next((p for p in players if p["puuid"] == summoner.pk), None)
        if me is None:
            continue
        team_kills = sum(p["kills"] for p in players if p["team"] == me["team"])
        rows.append({
            "id": match.match_id,
            "gameStart": match.game_start,
            "duration": match.game_duration,
            "patch": match.get_patch(),
            "win": me["win"],
            "me": me,
            "killParticipation": round((me["kills"] + me["assists"]) / team_kills * 100) if team_kills else 0,
            "teams": [
                {"id": team, "win": any(p["win"] for p in players if p["team"] == team),
                 "players": [p for p in players if p["team"] == team]}
                for team in (Match.BLUE_TEAM, Match.RED_TEAM)
            ],
        })
    return rows


def _get_recent(summoner, images, sample_size=50, limit=7):
    """Teammates the summoner played with most in their last `sample_size` games."""
    recent_ids = list(Match.objects.filter(participants__summoner=summoner)
                      .values_list('match_id', flat=True)[:sample_size])
    my_team = dict(Participant.objects.filter(summoner=summoner, match_id__in=recent_ids)
                   .values_list('match_id', 'team'))

    games, wins = Counter(), Counter()
    teammates = (Participant.objects.filter(match_id__in=recent_ids).exclude(summoner=summoner)
                 .values_list('match_id', 'team', 'summoner_id', 'win'))
    for match_id, team, summoner_id, win in teammates:
        if my_team.get(match_id) != team:
            continue
        games[summoner_id] += 1
        wins[summoner_id] += int(win)

    top = [(sid, count) for sid, count in games.most_common(limit) if count > 1]
    summoners = Summoner.objects.select_related('profile_icon').in_bulk([sid for sid, _ in top])

    players = []
    for summoner_id, played in top:
        won = wins[summoner_id]
        players.append({
            **_summoner_card(summoners[summoner_id], images),
            "games": played,
            "wins": won,
            "losses": played - won,
            "winrate": round(won / played * 100),
        })
    return {"sampleSize": len(recent_ids), "players": players}


def _get_champion_stats(summoner, images):
    latest_year = (SummonerChampionStats.objects.filter(summoner=summoner).order_by('-year')
                   .values_list('year', flat=True).first())
    if not latest_year:
        return []
    stats = (SummonerChampionStats.objects.filter(summoner=summoner, year=latest_year, total_played__gt=0)
             .order_by('-total_played').select_related('champion')[:7])
    return [{
        "champion": {"id": s.champion.champion_id, "name": s.champion.name, "icon": images.champion(s.champion),
                     "splash": images.splash(s.champion)},
        "year": s.year,
        **_averages(s),
    } for s in stats]


def _get_account_stats(summoner):
    account_stats = AccountStats.objects.filter(summoner=summoner).order_by('-year').first()
    if not account_stats or account_stats.total_played == 0:
        return None
    thrown = account_stats.snowballs_thrown
    return {
        **_averages(account_stats),
        "year": account_stats.year,
        "snowballsThrown": thrown,
        "snowballsHit": account_stats.snowball_hits,
        "snowballHitRate": round(account_stats.snowball_hits / thrown * 100) if thrown else None,
    }


# ---------------------------------------------------------------------------------------------------------------------
# Endpoints

@require_GET
@ensure_csrf_cookie  # the frontend sends this cookie back as X-CSRFToken when it POSTs an update
def summoner_profile(request, game_name: str, tag: str):
    summoner, error = _lookup(request, game_name, tag)
    if error:
        return error

    images = Images()
    data = {"summoner": _summoner_card(summoner, images)}
    if summoner.being_parsed:
        return JsonResponse({**data, "status": "importing", "taskId": summoner.task_id})

    _note_profile_view(summoner)
    champions = _get_champion_stats(summoner, images)
    return JsonResponse({
        **data,
        "status": "ready",
        "accountStats": _get_account_stats(summoner),
        "champions": champions,
        "recentlyPlayedWith": _get_recent(summoner, images),
        "splash": champions[0]["champion"]["splash"] if champions else None,
    })


@require_GET
def summoner_matches(request, game_name: str, tag: str):
    summoner, error = _lookup(request, game_name, tag)
    if error:
        return error
    paginator = Paginator(_get_match_queryset(summoner), MATCHES_PER_PAGE)
    try:
        page = paginator.page(request.GET.get('page', 1))
    except PageNotAnInteger:
        return _error(400, "page must be a number")
    except EmptyPage:
        return JsonResponse({"matches": [], "page": None, "hasMore": False, "total": paginator.count})
    return JsonResponse({
        "matches": _build_matches(summoner, page, Images()),
        "page": page.number,
        "hasMore": page.has_next(),
        "total": paginator.count,
    })


@require_POST
def summoner_update(request, puuid: str):
    if len(puuid) > 100 or not Summoner.objects.filter(puuid=puuid).exists():
        return _error(404, "Unknown player")
    if _over_rate_limit(request, "update", UPDATE_RATE_LIMIT):
        return _error(429, SLOW_DOWN_MESSAGE, remainingCooldown=UPDATE_RATE_LIMIT[1])

    task, remaining_cooldown = queue_update(puuid)
    if task is None:
        return _error(429, "Updated recently. Try again soon.", remainingCooldown=remaining_cooldown)
    return JsonResponse({"taskId": task.id}, status=202)


@require_GET
def task_progress(request, task_id: str):
    if len(task_id) > 100:
        raise Http404
    info = Progress(AsyncResult(task_id)).get_info()
    progress = info.get("progress") or {}
    return JsonResponse({
        "state": info.get("state"),
        "complete": bool(info.get("complete")),
        "success": info.get("success"),
        "current": progress.get("current", 0),
        "total": progress.get("total", 0),
        "percent": progress.get("percent", 0),
    })


@require_GET
def champions(request):
    patches = ChampionStatsPatch.objects.values_list('patch', flat=True).distinct()
    latest_patch = max(patches, key=patch_sort_key, default=None)
    images = Images()
    rows = []
    if latest_patch:
        stats = ChampionStatsPatch.objects.filter(patch=latest_patch, total_played__gt=0).select_related('champion')
        total_games = sum(s.total_played for s in stats) / 10 or 1  # ten champions per game
        for s in stats:
            rows.append({
                "champion": {"id": s.champion.champion_id, "name": s.champion.name,
                             "title": s.champion.title, "icon": images.champion(s.champion)},
                "games": s.total_played,
                "wins": s.total_wins,
                "losses": s.total_losses,
                "winrate": round(s.total_wins / s.total_played * 100, 2),
                "pickrate": round(s.total_played / total_games * 100, 2),
            })
        rows.sort(key=lambda r: r["winrate"], reverse=True)
    return JsonResponse({"patch": latest_patch, "champions": rows})


@require_GET
def healthz(request):
    """For uptime monitors and Docker: 200 if the database and Redis answer, 503 otherwise."""
    checks = {}
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        checks["database"] = "ok"
    except Exception as err:
        checks["database"] = f"error: {type(err).__name__}"
    try:
        cache.set("healthz", "ok", timeout=10)
        checks["cache"] = "ok" if cache.get("healthz") == "ok" else "error"
    except Exception as err:
        checks["cache"] = f"error: {type(err).__name__}"
    healthy = all(value == "ok" for value in checks.values())
    return JsonResponse(checks, status=200 if healthy else 503)
