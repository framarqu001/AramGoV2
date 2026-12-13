import logging
import time
from collections import Counter

from django.core.cache import cache
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.db.models import Prefetch
from django.http import Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_POST
from riotwatcher import ApiError

from match_history.models import (
    AccountStats, ChampionStatsPatch, Match, Participant, Summoner, SummonerChampionStats, patch_sort_key,
)
from match_history.tasks import process_matches, update_matches
from match_history.util.populate_data import SummonerManager, normalize

logger = logging.getLogger(__name__)

MATCHES_PER_PAGE = 10
UPDATE_COOLDOWN_SECONDS = 600
NOT_FOUND_CACHE_SECONDS = 60 * 60  # remember unknown Riot IDs so bots can't burn API quota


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
    response = render(request, "match_history/exception.html", {'type': str(status), 'error': message})
    response.status_code = status
    return response


@require_POST
def update(request):
    summoner_id = request.POST.get('summoner_id')
    if not summoner_id:
        return JsonResponse({'error': 'Summoner ID is required'}, status=400)
    if not Summoner.objects.filter(puuid=summoner_id).exists():
        return JsonResponse({'error': 'Unknown summoner'}, status=404)

    # Keyed on the summoner alone, so clearing cookies doesn't skip the cooldown.
    cache_key = f'update-cooldown-{summoner_id}'
    current_time = time.time()
    last_update_time = cache.get(cache_key)
    if last_update_time:
        remaining_cooldown = UPDATE_COOLDOWN_SECONDS - (current_time - last_update_time)
        if remaining_cooldown > 0:
            return JsonResponse({
                'error': 'Cooldown active. Please wait.',
                'remaining_cooldown': int(remaining_cooldown)
            }, status=429)

    cache.set(cache_key, current_time, timeout=UPDATE_COOLDOWN_SECONDS)
    task = update_matches.delay(summoner_id)
    return JsonResponse({'task_id': task.id}, status=202)


def details(request, game_name: str, tag: str):
    summoner = _find_or_import_summoner(game_name, tag)

    if summoner.being_parsed:
        return render(request, 'match_history/details.html', {"task_id": summoner.task_id, "summoner": summoner})

    is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest'
    section = request.GET.get('section')
    if is_ajax and section == 'update':
        return update_page(summoner)

    paginator = Paginator(_get_match_queryset(summoner), MATCHES_PER_PAGE)
    page_number = request.GET.get('page', 1)

    if is_ajax and section == 'paginate':
        try:
            page = paginator.page(page_number)
        except (EmptyPage, PageNotAnInteger):  # no more matches to load
            return HttpResponse(status=204)
        return render(request, 'match_history/match_list.html', {"matches": _build_match_rows(summoner, page)})

    page_obj = paginator.get_page(page_number)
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
    try:
        game_name, tag = normalize(full_name).split("#")
    except ValueError:
        raise Http404("This Page Does Not Exist")
    if not game_name or not tag:
        raise Http404("This Page Does Not Exist")

    _find_or_import_summoner(game_name, tag)
    return HttpResponseRedirect(reverse("match_history:details", args=[game_name, tag]))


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


def _find_or_import_summoner(game_name, tag):
    """Return the summoner for a Riot ID, starting a full import if we've never seen them.

    Raises Http404 if Riot doesn't know the ID either. Misses are cached so repeated requests
    for made-up names don't hit the Riot API.
    """
    game_name, tag = normalize(game_name), normalize(tag)
    summoner = Summoner.objects.filter(normalized_game_name=game_name, normalized_tag_line=tag).first()
    if summoner:
        return summoner

    miss_key = f"summoner-miss-{game_name}-{tag}"
    if cache.get(miss_key):
        raise Http404("This Page Does Not Exist")

    try:
        summoner = SummonerManager("americas", "na1").create_summoner(game_name, tag)
    except ApiError as err:
        status = getattr(getattr(err, "response", None), "status_code", None)
        if status == 404:
            logger.info("%s#%s not found on Riot servers", game_name, tag)
            cache.set(miss_key, True, timeout=NOT_FOUND_CACHE_SECONDS)
        else:
            # 401/403 = expired or invalid RIOT_API_KEY, 429 = rate limited. Don't remember these as "not found".
            logger.error("Riot API error %s looking up %s#%s: %s", status, game_name, tag, err)
        raise Http404("This Page Does Not Exist")

    task = process_matches.delay(summoner.puuid)
    Summoner.objects.filter(pk=summoner.pk).update(task_id=task.task_id)
    summoner.task_id = task.task_id
    return summoner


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
