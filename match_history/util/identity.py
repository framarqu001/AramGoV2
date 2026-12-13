"""Who is who: mapping Riot IDs (Name#TAG) to players, through renames and API-key changes.

The puuid is a player's identity; the Riot ID is just their current display name. Two things break a
naive "look up by name" approach:

* Renames. A player changes Name#TAG; their old name may later be taken by somebody else.
  -> names are re-checked with Riot (at most once a day per player), a name belongs to at most one row,
     and old URLs redirect to the new name.
* API-key changes. Riot encrypts puuids per API application, so after switching keys every stored puuid
  is unreadable (Riot answers 400) and the same player comes back with a new puuid.
  -> when Riot gives a new puuid for a name, any row holding that name whose puuid Riot can no longer
     read is the same player under the old key: its games and stats are merged into the new row.
"""
import logging
from datetime import timedelta

import requests
from django.db import transaction
from django.utils import timezone
from riotwatcher import ApiError

from match_history.models import (
    AccountStats, Participant, ProfileIcon, Summoner, SummonerChampionStats,
)
from match_history.util.populate_data import (
    PuuidInvalid, SummonerManager, increment, is_decrypt_error, normalize,
)
from match_history.util.riot import RiotAuthError, RiotBusy, status_of

logger = logging.getLogger(__name__)

NAME_RECHECK_AFTER = timedelta(days=1)

ACCOUNT_STAT_FIELDS = ['total_played', 'total_wins', 'total_losses', 'total_kills', 'total_deaths',
                       'total_assists', 'snowballs_thrown', 'snowball_hits']
CHAMPION_STAT_FIELDS = ['total_played', 'duration_played', 'total_creep_score', 'total_wins', 'total_losses',
                        'total_kills', 'total_deaths', 'total_assists']


class SummonerNotFound(Exception):
    pass


class RiotUnavailable(Exception):
    """Riot couldn't answer right now: bad key, rate limit, outage or network."""


def _riot(fn, *args):
    """Run a Riot lookup, translating every "can't ask Riot right now" failure into RiotUnavailable."""
    try:
        return fn(*args)
    except ApiError as err:  # must come first: ApiError is itself a requests.RequestException
        status = status_of(err)
        if status in (400, 404):
            raise
        raise RiotUnavailable(f"Riot API {status}") from err
    except (RiotAuthError, RiotBusy, requests.RequestException) as err:
        raise RiotUnavailable(str(err)) from err


# ---------------------------------------------------------------------- names
def claim_name(summoner, game_name, tag_line):
    """Give `summoner` this Riot ID (confirmed with Riot just now) and take it away from anyone else.

    Older rows keep their display name for history but can no longer be found by it, so a lookup
    of this name can only ever land on the current owner.
    """
    norm_name, norm_tag = normalize(game_name), normalize(tag_line)
    (Summoner.objects.filter(normalized_game_name=norm_name, normalized_tag_line=norm_tag)
     .exclude(pk=summoner.pk)
     .update(normalized_game_name='', normalized_tag_line='', name_checked_at=None))
    fields = dict(game_name=game_name, tag_line=tag_line, normalized_game_name=norm_name,
                  normalized_tag_line=norm_tag, name_checked_at=timezone.now())
    Summoner.objects.filter(pk=summoner.pk).update(**fields)
    for name, value in fields.items():
        setattr(summoner, name, value)
    return summoner


def name_is_fresh(summoner):
    return summoner.name_checked_at is not None and timezone.now() - summoner.name_checked_at < NAME_RECHECK_AFTER


def refresh_name(summoner, manager):
    """Ask Riot for this player's current Riot ID and store it. Raises PuuidInvalid for an old-key puuid."""
    try:
        account = _riot(manager.account_by_puuid, summoner.puuid)
    except ApiError as err:
        if is_decrypt_error(err):
            raise PuuidInvalid(summoner.puuid) from err
        raise
    return claim_name(summoner, account["gameName"], account["tagLine"])


# ---------------------------------------------------------------------- merging
@transaction.atomic
def merge_summoners(old, new):
    """Move everything `old` owns onto `new` (same player, puuid from an earlier API key), then delete `old`.

    Their games never overlap: each match was saved once, under whichever puuid Riot gave at the time.
    So stats can simply be added together.
    """
    moved = Participant.objects.filter(summoner=old).update(summoner=new)
    for stats in AccountStats.objects.filter(summoner=old):
        increment(AccountStats, {"summoner_id": new.pk, "year": stats.year},
                  **{f: getattr(stats, f) for f in ACCOUNT_STAT_FIELDS})
    for stats in SummonerChampionStats.objects.filter(summoner=old):
        increment(SummonerChampionStats, {"summoner_id": new.pk, "champion_id": stats.champion_id, "year": stats.year},
                  **{f: getattr(stats, f) for f in CHAMPION_STAT_FIELDS})

    keep = {}
    if old.full_import_done and not new.full_import_done:
        keep["full_import_done"] = True
    if old.last_viewed and (new.last_viewed is None or old.last_viewed > new.last_viewed):
        keep["last_viewed"] = old.last_viewed
    if keep:
        Summoner.objects.filter(pk=new.pk).update(**keep)
        for name, value in keep.items():
            setattr(new, name, value)
    old.delete()  # cascades its (now copied) stats rows
    logger.info("Merged old-key puuid %s into %s (%d games moved)", old.pk, new.pk, moved)
    return new


def _puuid_unreadable(summoner, manager):
    """True if Riot can't decrypt this row's puuid with the current key. Also refreshes its name if it can."""
    try:
        refresh_name(summoner, manager)
        return False
    except PuuidInvalid:
        return True
    except ApiError:  # 404 etc.: leave it alone
        return False


# ---------------------------------------------------------------------- lookup
def candidates_for(game_name, tag):
    return list(Summoner.objects.select_related('profile_icon')
                .filter(normalized_game_name=game_name, normalized_tag_line=tag)
                .order_by('-name_checked_at', '-last_updated'))


def fresh_match(game_name, tag):
    """The player with this Riot ID if we confirmed it recently, without asking Riot."""
    candidates = candidates_for(game_name, tag)
    if len(candidates) == 1 and name_is_fresh(candidates[0]):
        return candidates[0]
    return None


def _get_or_create_by_puuid(puuid, manager):
    summoner = Summoner.objects.filter(pk=puuid).first()
    if summoner:
        return summoner
    info = _riot(manager.summoner_by_puuid, puuid)
    icon = ProfileIcon.objects.filter(profile_id=str(info.get("profileIconId"))).first()
    summoner, _ = Summoner.objects.get_or_create(
        puuid=puuid, defaults={"summoner_level": info.get("summonerLevel"), "profile_icon": icon})
    return summoner


def resolve_riot_id(game_name, tag, manager=None):
    """Return the Summoner who owns this (normalized) Riot ID right now, according to Riot.

    Follows renames: if nobody has the name any more but we knew who had it, returns that player
    (now carrying their new name, so callers can redirect). Merges rows left over from an earlier API key.
    Raises SummonerNotFound, or RiotUnavailable if Riot can't be asked and we know nothing locally.
    """
    manager = manager or SummonerManager(interactive=True)
    candidates = candidates_for(game_name, tag)

    try:
        account = _riot(manager.account_by_riot_id, game_name, tag)
    except RiotUnavailable:
        if candidates:  # degrade gracefully: show what we have
            return candidates[0]
        raise
    except ApiError as err:
        if status_of(err) != 404:
            raise SummonerNotFound() from err
        # Nobody holds this name now. If we knew who did, they renamed: find their new name.
        for candidate in candidates:
            try:
                return refresh_name(candidate, manager)
            except (PuuidInvalid, ApiError, RiotUnavailable):
                continue
        raise SummonerNotFound()

    summoner = _get_or_create_by_puuid(account["puuid"], manager)
    claim_name(summoner, account["gameName"], account["tagLine"])

    for candidate in candidates:
        if candidate.pk == summoner.pk:
            continue
        try:
            if _puuid_unreadable(candidate, manager):
                summoner = merge_summoners(candidate, summoner)
        except RiotUnavailable:
            # Can't tell right now; claim_name already made the name point at the right player.
            logger.info("Could not check old row %s for a merge; will retry on a later lookup", candidate.pk)
    return summoner


def migrate_puuid(summoner, manager=None):
    """The stored puuid is from another API key: look the player up by Riot ID and move them to the new puuid.

    Returns the Summoner to use from now on. Raises SummonerNotFound if their Riot ID changed too
    (nothing links the two then), RiotUnavailable if Riot can't be asked.
    """
    manager = manager or SummonerManager()
    if not summoner.game_name or not summoner.tag_line:
        raise SummonerNotFound()
    try:
        account = _riot(manager.account_by_riot_id, summoner.game_name, summoner.tag_line)
    except ApiError as err:
        raise SummonerNotFound() from err
    if account["puuid"] == summoner.pk:
        return summoner
    new = _get_or_create_by_puuid(account["puuid"], manager)
    claim_name(new, account["gameName"], account["tagLine"])
    return merge_summoners(summoner, new)
