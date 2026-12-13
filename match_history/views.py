import logging

import requests
from collections import Counter

from django.core.cache import cache
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.db import connection
from django.db.models import Prefetch
from django.http import Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST
from riotwatcher import ApiError

from match_history.models import (
    AccountStats, ChampionStatsPatch, Match, Participant, Summoner, SummonerChampionStats, patch_sort_key,
)
from match_history.tasks import AUTO_REFRESH_AFTER, queue_full_import, queue_update
from match_history.util.populate_data import SummonerManager, normalize
from match_history.util.riot import RiotAuthError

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

NOT_FOUND_MESSAGE = "We couldn't find that summoner. Check the name and tag, for example Name#NA1."
BAD_ID_MESSAGE = "Enter a Riot ID with a tag, for example Name#NA1."
RIOT_DOWN_MESSAGE = "Riot's servers aren't responding right now. Please try again in a few minutes."
SLOW_DOWN_MESSAGE = "Too many searches. Please wait a minute and try again."


class RiotUnavailable(Exception):
    """Riot's API refused or failed the request (expired key, rate limit, outage)."""


class SummonerNotFound(Exception):
    pass


class RateLimited(Exception):
    pass


def _error_page(request, status, message):
    response = render(request, "match_history/exception.html", {'type': str(status), 'error': message})
    response.status_code = status
    return response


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


def home(request):
    return render(request, 'match_history/index.html')


def about(request):
    return render(request, "match_history/about.html")


def handlerException(request, exception=None):
    if exception is None:
        status, message = 500, "Something went wrong"
    elif isinstance(exception, Http404):
        status, message = 404, "This Page Does Not Exist"
    else:
        status, message = 400, "Bad Request"
    if status != 404:
        logger.warning("Error page %s for %s: %r", status, request.path, exception)
    return _error_page(request, status, message)


@require_POST
def update(request):
    summoner_id = request.POST.get('summoner_id')
    if not summoner_id:
        return JsonResponse({'error': 'Summoner ID is required'}, status=400)
    if len(summoner_id) > 100 or not Summoner.objects.filter(puuid=summoner_id).exists():
        return JsonResponse({'error': 'Unknown summoner'}, status=404)
    if _over_rate_limit(request, "update", UPDATE_RATE_LIMIT):
        return JsonResponse({'error': SLOW_DOWN_MESSAGE, 'remaining_cooldown': UPDATE_RATE_LIMIT[1]}, status=429)

    task, remaining_cooldown = queue_update(summoner_id)
    if task is None:
        return JsonResponse({'error': 'Cooldown active. Please wait.', 'remaining_cooldown': remaining_cooldown},
                            status=429)
    return JsonResponse({'task_id': task.id}, status=202)


def details(request, game_name: str, tag: str):
    riot_id = _parse_riot_id(game_name, tag)
    if riot_id is None:
        return _error_page(request, 404, NOT_FOUND_MESSAGE)
    try:
        summoner = _find_or_import_summoner(request, *riot_id)
    except SummonerNotFound:
        return _error_page(request, 404, NOT_FOUND_MESSAGE)
    except RiotUnavailable:
        return _error_page(request, 503, RIOT_DOWN_MESSAGE)
    except RateLimited:
        return _error_page(request, 429, SLOW_DOWN_MESSAGE)

    if summoner.being_parsed:
        return render(request, 'match_history/details.html', {"task_id": summoner.task_id, "summoner": summoner})

    is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest'
    section = request.GET.get('section')
    if is_ajax and section == 'update':
        return update_page(summoner)
    if not is_ajax:
        _note_profile_view(summoner)

    paginator = Paginator(_get_match_queryset(summoner), MATCHES_PER_PAGE)
    page_number = request.GET.get('page', 1)

    if is_ajax and section == 'paginate':
        try:
            page = paginator.page(page_number)
        except (EmptyPage, PageNotAnInteger):  # no more matches to load
            return HttpResponse(status=204)
        return render(request, 'match_history/match_list.html', {"matches": _build_match_rows(summoner, page)})

    page_obj = paginator.get_page(page_number)
    # A full page shows every game, so none are "new" for the Update button any more
    # (background refreshes mark the games they add as new).
    Match.objects.filter(participants__summoner=summoner, new_match=True).update(new_match=False)
    summoner_champion_stats = list(_get_champions_queryset(summoner))
    main_champ = summoner_champion_stats[0].champion if summoner_champion_stats else None

    context = {
        "summoner": summoner,
        "matches": _build_match_rows(summoner, page_obj),
        "account_stats": _get_account_stats(summoner),
        "champion_stats": _get_champion_stats_data(summoner_champion_stats),
        "recent_list": _get_recent(summoner),
        "main_champ": main_champ,
    }
    return render(request, 'match_history/details.html', context)


def summoner(request):
    if request.method != 'POST':
        return HttpResponseRedirect(reverse("match_history:home"))

    full_name = request.POST.get('full_name') or ''
    parts = full_name.split("#")
    riot_id = _parse_riot_id(*parts) if len(parts) == 2 else None
    if riot_id is None:
        return _error_page(request, 400, BAD_ID_MESSAGE)

    try:
        _find_or_import_summoner(request, *riot_id)
    except SummonerNotFound:
        return _error_page(request, 404, NOT_FOUND_MESSAGE)
    except RiotUnavailable:
        return _error_page(request, 503, RIOT_DOWN_MESSAGE)
    except RateLimited:
        return _error_page(request, 429, SLOW_DOWN_MESSAGE)
    return HttpResponseRedirect(reverse("match_history:details", args=riot_id))


def champions(request):
    patches = ChampionStatsPatch.objects.values_list('patch', flat=True).distinct()
    latest_patch = max(patches, key=patch_sort_key, default=None)

    champion_data = []
    if latest_patch:
        champion_query = ChampionStatsPatch.objects.filter(patch=latest_patch).select_related('champion')
        for champion_stat in champion_query:
            champion_data.append((champion_stat.champion.name, (
                champion_stat.patch,
                champion_stat.total_played,
                champion_stat.total_wins,
                champion_stat.total_losses,
            )))
    return render(request, 'match_history/champions.html', {'champion_query': champion_data, 'patch': latest_patch})


# ----------------------------------------------------------------------------------------------------------------------
def update_page(summoner):
    account_stats = _get_account_stats(summoner)
    data = {
        'account_summary': render_to_string('match_history/account_summary.html', {'account_stats': account_stats}),
        'snowballs': render_to_string('match_history/snowballs.html', {'account_stats': account_stats}),
        'champion_list': render_to_string('match_history/champ_list.html', {
            'champion_stats': _get_champion_stats_data(list(_get_champions_queryset(summoner)))}),
        'recent_list': render_to_string('match_history/recent_list.html', {'recent_list': _get_recent(summoner)}),
        'match_list': render_to_string('match_history/match_list.html', {'matches': _get_new_match_data(summoner)}),
    }
    return JsonResponse(data)


def _find_or_import_summoner(request, game_name, tag):
    """Return the summoner for a normalized Riot ID, starting a full import if we've never seen them.

    Raises SummonerNotFound if Riot doesn't know the ID, RiotUnavailable if Riot's API failed, and
    RateLimited if this client is making too many new lookups. Misses are cached so repeated requests
    for made-up names don't hit the Riot API.
    """
    summoner = Summoner.objects.filter(normalized_game_name=game_name, normalized_tag_line=tag).first()
    if summoner:
        return summoner

    miss_key = f"summoner-miss-{game_name}-{tag}"
    if cache.get(miss_key):
        raise SummonerNotFound()
    if cache.get("riot-api-down"):
        raise RiotUnavailable()
    if _over_rate_limit(request, "lookup", LOOKUP_RATE_LIMIT):
        raise RateLimited()

    try:
        # attempts=1: a visitor gets an answer now; background imports do the retrying.
        summoner = SummonerManager("americas", "na1", attempts=1).create_summoner(game_name, tag)
    except RiotAuthError as err:
        logger.error("Riot rejected the API key looking up %s#%s: %s", game_name, tag, err)
        cache.set("riot-api-down", True, timeout=RIOT_DOWN_CACHE_SECONDS)
        raise RiotUnavailable()
    except ApiError as err:
        status = getattr(getattr(err, "response", None), "status_code", None)
        if status == 404:
            logger.info("%s#%s not found on Riot servers", game_name, tag)
            cache.set(miss_key, True, timeout=NOT_FOUND_CACHE_SECONDS)
            raise SummonerNotFound()
        # 401/403 = expired or invalid RIOT_API_KEY, 429 = rate limited, 5xx = Riot outage.
        logger.error("Riot API error %s looking up %s#%s: %s", status, game_name, tag, err)
        if status in (401, 403) or (status or 0) >= 500:
            cache.set("riot-api-down", True, timeout=RIOT_DOWN_CACHE_SECONDS)
        raise RiotUnavailable()
    except requests.RequestException as err:
        logger.error("Could not reach Riot API looking up %s#%s: %s", game_name, tag, err)
        raise RiotUnavailable()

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


def _match_prefetch():
    return Prefetch('participants', queryset=Participant.objects.select_related(
        'summoner', 'champion', "spell1", "spell2", "rune1", "rune2", "item1", "item2", "item3",
        'item4', 'item5', 'item6', 'summoner__profile_icon'), to_attr='all_participants')


def _get_match_queryset(summoner):
    return Match.objects.filter(participants__summoner=summoner).prefetch_related(_match_prefetch())


def _build_match_rows(summoner, matches):
    """Turn matches into (match, main participant, blue team, red team, stats) rows for the templates.

    Matches where the summoner's own row is missing (e.g. their champion wasn't in the DB yet) are skipped
    instead of crashing the page.
    """
    rows = []
    for match in matches:
        main_participant = None
        blue_team, red_team = [], []
        for participant in match.all_participants:
            if participant.summoner_id == summoner.pk:
                main_participant = participant
            (blue_team if participant.team == Match.BLUE_TEAM else red_team).append(participant)
        if main_participant is None:
            continue

        deaths = main_participant.deaths
        kda = (main_participant.kills + main_participant.assists) / deaths if deaths else 0
        cs_min = main_participant.creep_score / (match.game_duration / 60) if match.game_duration > 0 else 0
        rows.append((match, main_participant, blue_team, red_team, {"kda": f"{kda:.2f}", "cs_min": f"{cs_min:.1f}"}))
    return rows


def _get_new_match_data(summoner):
    matches = list(_get_match_queryset(summoner).filter(new_match=True))
    rows = _build_match_rows(summoner, matches)
    Match.objects.filter(pk__in=[m.pk for m in matches]).update(new_match=False)
    return rows


def _get_recent(summoner, sample_size=50, limit=7):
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

    recent_stats = []
    for summoner_id, played in top:
        won = wins[summoner_id]
        recent_stats.append({
            'participant': summoners[summoner_id],
            'total_wins': won,
            'total_losses': played - won,
            'winrate': int(round(won / played * 100)),
        })
    return len(recent_ids), recent_stats


def _trim(value, digits):
    return f"{value:.{digits}f}".rstrip('0').rstrip('.')


def _averages(stat):
    played = stat.total_played
    kills, deaths, assists = stat.total_kills / played, stat.total_deaths / played, stat.total_assists / played
    kda = (kills + assists) / deaths if deaths else 0
    return {
        "total_played": played,
        "total_wins": stat.total_wins,
        "total_losses": stat.total_losses,
        "winrate": int(round(stat.total_wins / played * 100)),
        "kills": _trim(kills, 1),
        "deaths": _trim(deaths, 1),
        "assists": _trim(assists, 1),
        "kda": _trim(kda, 2),
    }


def _get_champion_stats_data(summoner_champion_stats):
    if not summoner_champion_stats:
        return None
    return [(stat.champion, {**_averages(stat), "year": stat.year})
            for stat in summoner_champion_stats if stat.total_played > 0]


def _get_account_stats(summoner):
    account_stats = AccountStats.objects.filter(summoner=summoner).order_by('-year').first()
    if not account_stats or account_stats.total_played == 0:
        return None
    return {
        **_averages(account_stats),
        "snowballs_hitrate": account_stats.get_snowball_percent(),
        'snowballs_thrown': account_stats.snowballs_thrown,
    }


def _get_champions_queryset(summoner):
    latest_year = (SummonerChampionStats.objects.filter(summoner=summoner).order_by('-year')
                   .values_list('year', flat=True).first())
    if not latest_year:
        return SummonerChampionStats.objects.none()
    return (SummonerChampionStats.objects.filter(summoner=summoner, year=latest_year)
            .order_by('-total_played').select_related('champion')[:7])
