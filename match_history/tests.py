import io
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import MagicMock, patch

import requests
from django.core.cache import cache
from django.db import connection
from django.db.models import F
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from riotwatcher import ApiError

from AramGoV2.util import current_patch
from match_history.models import (
    AccountStats, Champion, ChampionStatsPatch, Item, Match, Participant, ProfileIcon, Rune, Summoner,
    SummonerChampionStats, SummonerSpell,
)
from match_history.tasks import process_matches, recover_stuck_imports, refresh_active_summoners, refresh_names
from match_history.util.populate_data import MatchManager, PuuidInvalid, _convert_stamp
from match_history.util.riot import RiotAuthError, RiotBusy, acquire, call_riot

GAME_START_MS = 1_725_000_000_000  # 2024-08-30


def riot_error(status):
    return ApiError(str(status), response=MagicMock(status_code=status, headers={}))


class FakeRiot:
    """Stands in for SummonerManager: accounts by puuid, puuids from an old API key, or a blanket error."""

    def __init__(self):
        self.accounts = {}          # puuid -> (gameName, tagLine)
        self.old_key_puuids = set()  # Riot answers 400 for these
        self.error = None
        self.calls = 0

    def _check(self):
        self.calls += 1
        if self.error:
            raise self.error

    def account_by_riot_id(self, game_name, tag):
        self._check()
        for puuid, (name, tagline) in self.accounts.items():
            if (name.replace(" ", "").lower(), tagline.lower()) == (game_name.replace(" ", "").lower(), tag.lower()):
                return {"puuid": puuid, "gameName": name, "tagLine": tagline}
        raise riot_error(404)

    def account_by_puuid(self, puuid):
        self._check()
        if puuid in self.old_key_puuids:
            raise riot_error(400)
        if puuid not in self.accounts:
            raise riot_error(404)
        name, tagline = self.accounts[puuid]
        return {"puuid": puuid, "gameName": name, "tagLine": tagline}

    def summoner_by_puuid(self, puuid):
        self._check()
        return {"summonerLevel": 30, "profileIconId": 1}


def make_participant_data(i, puuid, champion="Aatrox", win=True, team=100, items=None):
    items = items or [0] * 7
    data = {
        "puuid": puuid,
        "riotIdGameName": f"Player {i}",
        "riotIdTagline": "NA1",
        "summonerName": "",
        "summonerLevel": 100,
        "profileIcon": 1,
        "championName": champion,
        "teamId": team,
        "win": win,
        "kills": 5, "deaths": 2, "assists": 10,
        "totalMinionsKilled": 30,
        "summoner1Id": 32, "summoner2Id": 4,
        "summoner1Casts": 8, "summoner2Casts": 1,
        "challenges": {"snowballsHit": 3},
        "perks": {"styles": [{"selections": [{"perk": 8005}], "style": 8000}, {"style": 8100}]},
    }
    for slot, item_id in enumerate(items):
        data[f"item{slot}"] = item_id
    return data


def make_match_info(match_id, participants, game_start_ms=GAME_START_MS):
    return {
        "metadata": {"matchId": match_id, "participants": [p["puuid"] for p in participants]},
        "info": {
            "gameStartTimestamp": game_start_ms,
            "gameDuration": 1200,
            "gameMode": "ARAM",
            "gameVersion": "14.17.612.1234",
            "teams": [{"win": True}, {"win": False}],
            "participants": participants,
        },
    }


class StaticDataMixin:
    def create_static_data(self):
        self.aatrox = Champion.objects.create(champion_id="Aatrox", name="Aatrox", title="The Darkin Blade",
                                              image_path="Aatrox.png", splash_image_path="Aatrox_0.jpg")
        self.ahri = Champion.objects.create(champion_id="Ahri", name="Ahri", title="the Nine-Tailed Fox",
                                            image_path="Ahri.png", splash_image_path="Ahri_0.jpg")
        self.snowball = SummonerSpell.objects.create(spell_id=32, name="Mark", image_path="mark.png")
        self.flash = SummonerSpell.objects.create(spell_id=4, name="Flash", image_path="flash.png")
        for item_id in (1001, 1011, 3006):
            Item.objects.create(item_id=str(item_id), name=f"Item {item_id}", image_path=f"{item_id}.png")


class ModelTests(TestCase):
    def test_duration_pads_seconds(self):
        match = Match(game_duration=12 * 60 + 5)
        self.assertEqual(match.get_duration(), "12:05")

    def test_convert_stamp_is_timezone_aware_utc(self):
        converted = _convert_stamp(GAME_START_MS)
        self.assertEqual(converted.utcoffset(), timedelta(0))
        self.assertEqual(converted, datetime.fromtimestamp(GAME_START_MS / 1000, tz=dt_timezone.utc))


class CurrentPatchTests(TestCase):
    def setUp(self):
        cache.clear()

    @patch("AramGoV2.util.current_patch.requests.get")
    def test_fetches_and_caches_on_miss(self, mock_get):
        mock_get.return_value.json.return_value = ["14.24.1", "14.23.1"]
        self.assertEqual(current_patch.get_current_patch(), "14.24.1")
        self.assertEqual(current_patch.get_current_patch(), "14.24.1")
        mock_get.assert_called_once()

    @patch("AramGoV2.util.current_patch.requests.get", side_effect=requests.ConnectionError("down"))
    def test_falls_back_when_data_dragon_is_down(self, _mock_get):
        self.assertEqual(current_patch.get_current_patch(), current_patch.FALLBACK_PATCH)

    @patch("AramGoV2.util.current_patch.requests.get")
    def test_app_startup_does_not_call_data_dragon(self, mock_get):
        from django.apps import apps
        apps.get_app_config("match_history").ready()
        mock_get.assert_not_called()


class MatchManagerTests(StaticDataMixin, TestCase):
    def setUp(self):
        self.create_static_data()
        self.main = Summoner.objects.create(puuid="main", game_name="Main", tag_line="NA1",
                                            normalized_game_name="main", normalized_tag_line="na1",
                                            being_parsed=True)
        self.manager = MatchManager("americas", "na1", self.main)
        self.participants = [make_participant_data(0, "main", items=[1001, 1011, 0, 0, 0, 3006, 0])]
        self.participants += [make_participant_data(i, f"p{i}", team=100 if i < 5 else 200, win=i < 5)
                              for i in range(1, 10)]
        self.match_info = make_match_info("NA1_1", self.participants)

    def test_items_map_riot_slots_0_to_5_onto_item1_to_item6(self):
        self.manager._save_match("NA1_1", self.match_info)
        participant = Participant.objects.get(match_id="NA1_1", summoner=self.main)
        self.assertEqual(participant.item1_id, "1001")
        self.assertEqual(participant.item2_id, "1011")
        self.assertIsNone(participant.item3)
        self.assertEqual(participant.item6_id, "3006")

    def test_stats_are_counted_once_when_match_is_saved_twice(self):
        self.manager._save_match("NA1_1", self.match_info)
        self.manager._save_match("NA1_1", self.match_info)
        self.assertEqual(Participant.objects.filter(match_id="NA1_1").count(), 10)
        account = AccountStats.objects.get(summoner=self.main)
        self.assertEqual(account.total_played, 1)
        self.assertEqual(account.total_kills, 5)
        self.assertEqual(account.snowballs_thrown, 8)
        self.assertEqual(account.snowball_hits, 3)
        self.assertEqual(SummonerChampionStats.objects.get(summoner=self.main).total_played, 1)
        self.assertEqual(ChampionStatsPatch.objects.get(champion=self.aatrox, patch="14.17").total_played, 10)

    def test_saving_a_match_does_not_clear_being_parsed(self):
        self.manager._save_match("NA1_1", self.match_info)
        self.main.refresh_from_db()
        self.assertTrue(self.main.being_parsed)

    @patch("match_history.util.populate_data.refresh_static_data")
    def test_unknown_champion_triggers_one_asset_refresh_then_is_skipped(self, refresh):
        self.participants[3]["championName"] = "BrandNewChamp"
        self.manager._save_match("NA1_1", make_match_info("NA1_1", self.participants))
        self.assertEqual(Participant.objects.filter(match_id="NA1_1").count(), 9)
        self.manager._save_match("NA1_2", make_match_info("NA1_2", self.participants))
        refresh.assert_called_once()

    @patch("match_history.util.populate_data.refresh_static_data")
    def test_new_champion_is_picked_up_after_asset_refresh(self, refresh):
        self.participants[3]["championName"] = "BrandNewChamp"
        refresh.side_effect = lambda: Champion.objects.create(
            champion_id="BrandNewChamp", name="New", title="t", image_path="n.png", splash_image_path="n.jpg")
        self.manager._save_match("NA1_1", make_match_info("NA1_1", self.participants))
        self.assertEqual(Participant.objects.filter(match_id="NA1_1").count(), 10)

    def test_saving_a_match_uses_a_bounded_number_of_queries(self):
        self.manager._load_lookups()
        # 10 players x 3 stat rows (each a single UPDATE once the rows exist) plus a handful of bulk queries.
        self.manager._save_match("NA1_0", make_match_info("NA1_0", self.participants))
        with CaptureQueriesContext(connection) as queries:
            self.manager._save_match("NA1_1", make_match_info("NA1_1", self.participants))
        self.assertLessEqual(len(queries), 45)  # was ~150-200 before the bulk rewrite

    def test_bad_api_key_stops_the_import_instead_of_skipping_every_match(self):
        self.manager._get_all = MagicMock(return_value=["NA1_1"])
        self.manager._watcher = MagicMock()
        self.manager._watcher.match.by_id.side_effect = ApiError("401", response=MagicMock(status_code=401))
        with self.assertRaises(RiotAuthError):
            self.manager.process_matches()

    def test_process_matches_retries_failed_fetches_and_finishes(self):
        self.manager._get_all = MagicMock(return_value=["NA1_1"])
        calls = []

        def flaky(match_id):
            calls.append(match_id)
            return self.match_info if len(calls) > 1 else None

        self.manager._get_match_info = flaky
        self.manager.process_matches()
        self.main.refresh_from_db()
        self.assertTrue(Match.objects.filter(match_id="NA1_1").exists())
        self.assertFalse(self.main.being_parsed)
        self.assertEqual(self.main.parsed_matches, 1)
        self.assertEqual(self.main.total_matches, 1)


class RiotRetryTests(TestCase):
    def _error(self, status, retry_after=None):
        response = MagicMock(status_code=status, headers={"Retry-After": retry_after} if retry_after else {})
        return ApiError(str(status), response=response)

    def test_rate_limit_is_retried_after_waiting(self):
        fn = MagicMock(side_effect=[self._error(429, "3"), self._error(503), {"ok": True}])
        waits = []
        self.assertEqual(call_riot(fn, sleep=waits.append), {"ok": True})
        self.assertEqual(waits, [3.0, 4])

    def test_gives_up_after_max_attempts(self):
        fn = MagicMock(side_effect=self._error(500))
        with self.assertRaises(ApiError):
            call_riot(fn, sleep=lambda _: None)
        self.assertEqual(fn.call_count, 4)

    def test_not_found_and_bad_key_are_not_retried(self):
        fn = MagicMock(side_effect=self._error(404))
        with self.assertRaises(ApiError):
            call_riot(fn, sleep=lambda _: None)
        fn = MagicMock(side_effect=self._error(401))
        with self.assertRaises(RiotAuthError):
            call_riot(fn, sleep=lambda _: None)
        self.assertEqual(fn.call_count, 1)

    def test_network_errors_are_retried(self):
        fn = MagicMock(side_effect=[requests.ConnectionError("reset"), "data"])
        self.assertEqual(call_riot(fn, sleep=lambda _: None), "data")


class ScheduledJobTests(TestCase):
    def setUp(self):
        cache.clear()
        patcher = patch("match_history.tasks.update_matches.delay")
        self.addCleanup(patcher.stop)
        self.update_delay = patcher.start()
        patcher = patch("match_history.tasks.process_matches.delay")
        self.addCleanup(patcher.stop)
        self.process_delay = patcher.start()
        self.process_delay.return_value.task_id = "restarted"

    def test_refresh_active_summoners_only_picks_recently_viewed_stale_profiles(self):
        now = timezone.now()
        Summoner.objects.create(puuid="due", last_viewed=now, last_refreshed=now - timedelta(hours=1))
        Summoner.objects.create(puuid="never", last_viewed=now)
        Summoner.objects.create(puuid="fresh", last_viewed=now, last_refreshed=now)
        Summoner.objects.create(puuid="forgotten", last_viewed=now - timedelta(days=30))
        Summoner.objects.create(puuid="importing", last_viewed=now, being_parsed=True)
        self.assertEqual(refresh_active_summoners(), 2)
        self.assertEqual({c.args[0] for c in self.update_delay.call_args_list}, {"due", "never"})
        # Running again right away queues nothing (cooldown).
        self.assertEqual(refresh_active_summoners(), 0)

    def test_stuck_imports_are_restarted_then_given_up_on(self):
        long_ago = timezone.now() - timedelta(hours=3)
        Summoner.objects.create(puuid="stuck", being_parsed=True, parse_started_at=long_ago)
        Summoner.objects.create(puuid="legacy", being_parsed=True)
        Summoner.objects.create(puuid="running", being_parsed=True, parse_started_at=timezone.now())
        self.assertEqual(recover_stuck_imports(), 2)
        self.assertEqual({c.args[0] for c in self.process_delay.call_args_list}, {"stuck", "legacy"})
        self.assertEqual(Summoner.objects.get(puuid="stuck").task_id, "restarted")

        for _ in range(3):
            Summoner.objects.filter(puuid="stuck").update(parse_started_at=long_ago)
            recover_stuck_imports()
        self.assertFalse(Summoner.objects.get(puuid="stuck").being_parsed)


class PopulateAssetsTests(TestCase):
    PAYLOADS = {
        "champion": {"data": {"Ahri": {"id": "Ahri", "name": "Ahri", "title": "fox", "image": {"full": "Ahri.png"}}}},
        "item": {"data": {"1001": {"name": "Boots", "image": {"full": "1001.png"}}}},
        "profileicon": {"data": {str(i): {"image": {"full": f"{i}.png"}} for i in range(1000)}},
        "summoner": {"data": {"SummonerFlash": {"key": "4", "name": "Flash", "image": {"full": "f.png"}}}},
        "runesReforged": [{"id": 8000, "name": "Precision", "icon": "p.png",
                           "slots": [{"runes": [{"id": 8005, "name": "Press the Attack", "icon": "pta.png"}]}]}],
    }

    def setUp(self):
        cache.clear()

    def _fetch(self, url):
        return self.PAYLOADS[url.rsplit("/", 1)[1].removesuffix(".json")]

    @patch("match_history.management.commands.populate_assets.refresh_patch", return_value="16.24.1")
    def test_loads_everything_in_bulk_and_is_idempotent(self, _patch):
        from django.core.management import call_command
        from match_history.management.commands.populate_assets import Command
        with patch.object(Command, "fetch", side_effect=self._fetch):
            with CaptureQueriesContext(connection) as queries:
                call_command("populate_assets", stdout=io.StringIO())
            self.assertLessEqual(len(queries), 10)  # a few bulk statements, not one per row (was ~7,000)
            self.PAYLOADS["champion"]["data"]["Ahri"]["title"] = "the Nine-Tailed Fox"
            cache.delete("ASSETS_PATCH")
            call_command("populate_assets", stdout=io.StringIO())
        self.assertEqual(Champion.objects.get(pk="Ahri").title, "the Nine-Tailed Fox")
        self.assertEqual(ProfileIcon.objects.count(), 1000)
        self.assertEqual(Rune.objects.count(), 2)

    @patch("match_history.management.commands.populate_assets.refresh_patch", return_value="16.24.1")
    def test_if_changed_skips_a_patch_already_loaded(self, _patch):
        from django.core.management import call_command
        from match_history.management.commands.populate_assets import Command
        with patch.object(Command, "fetch", side_effect=self._fetch) as fetch:
            call_command("populate_assets", if_changed=True, stdout=io.StringIO())
            call_command("populate_assets", if_changed=True, stdout=io.StringIO())
        self.assertEqual(fetch.call_count, 5)


class TaskTests(TestCase):
    def test_process_matches_with_missing_summoner_does_not_crash(self):
        process_matches.apply(args=["does-not-exist"]).get()

    @patch("match_history.tasks.MatchManager")
    def test_failed_import_clears_being_parsed(self, mock_manager):
        mock_manager.return_value.process_matches.side_effect = RuntimeError("boom")
        Summoner.objects.create(puuid="x", being_parsed=True)
        result = process_matches.apply(args=["x"])
        self.assertTrue(result.failed())
        self.assertFalse(Summoner.objects.get(puuid="x").being_parsed)


class ViewTests(StaticDataMixin, TestCase):
    def setUp(self):
        cache.clear()
        self.create_static_data()
        self.main = Summoner.objects.create(puuid="main", game_name="Main Guy", tag_line="NA1",
                                            normalized_game_name="mainguy", normalized_tag_line="na1",
                                            last_refreshed=timezone.now(), full_import_done=True,
                                            name_checked_at=timezone.now())
        self.riot = FakeRiot()
        self.riot.accounts["main"] = ("Main Guy", "NA1")
        self._patch("match_history.util.identity.SummonerManager").return_value = self.riot
        # Never run real imports from view tests.
        self.update_delay = self._patch("match_history.tasks.update_matches.delay")
        self.update_delay.return_value.id = "update-task"
        self.process_delay = self._patch("match_history.tasks.process_matches.delay")
        self.process_delay.return_value.task_id = "task-1"
        self._patch("match_history.views.get_current_patch").return_value = "14.17.1"  # no Data Dragon calls

    def _patch(self, target):
        patcher = patch(target)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def _add_match(self, match_id, minutes_ago, include_main=True, champion=None):
        match = Match.objects.create(match_id=match_id,
                                     game_start=datetime.now(dt_timezone.utc) - timedelta(minutes=minutes_ago),
                                     game_duration=1200, game_mode="ARAM", game_version="14.17.1", winner=100)
        players = [("main", 100)] if include_main else [("other0", 100)]
        players += [(f"mate{i}", 100) for i in range(1, 5)] + [(f"enemy{i}", 200) for i in range(5)]
        for puuid, team in players:
            summoner, _ = Summoner.objects.get_or_create(puuid=puuid, defaults={"game_name": puuid, "tag_line": "NA1"})
            Participant.objects.create(match=match, summoner=summoner, champion=champion or self.aatrox,
                                       kills=1, deaths=1, assists=1, creep_score=10, team=team, win=team == 100,
                                       game_name=puuid, spell1=self.snowball, spell2=self.flash)
        return match

    def _profile(self, riot_id):
        return self.client.get(f"/api/summoners/{riot_id}")

    def test_profile_and_matches(self):
        self._add_match("NA1_1", 10)
        self._add_match("NA1_2", 20)
        AccountStats.objects.create(summoner=self.main, total_played=2, total_wins=2, total_kills=2,
                                    total_deaths=2, total_assists=2, year=2024)
        response = self._profile("mainguy-na1")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "ready")
        self.assertEqual(data["summoner"]["slug"], "mainguy-na1")
        self.assertEqual(data["accountStats"]["winrate"], 100)
        recent = data["recentlyPlayedWith"]
        self.assertEqual(recent["sampleSize"], 2)
        self.assertEqual({p["puuid"] for p in recent["players"]}, {"mate1", "mate2", "mate3", "mate4"})
        self.assertEqual(recent["players"][0]["wins"], 2)
        self.assertIn("csrftoken", response.cookies)

        page = self.client.get("/api/summoners/mainguy-na1/matches").json()
        self.assertEqual((page["total"], page["hasMore"], len(page["matches"])), (2, False, 2))
        match = page["matches"][0]
        self.assertEqual(match["id"], "NA1_1")  # newest first
        self.assertEqual(match["me"]["puuid"], "main")
        self.assertEqual([len(t["players"]) for t in match["teams"]], [5, 5])
        self.assertEqual(self.client.get("/api/summoners/mainguy-na1/matches?page=9").json()["matches"], [])
        self.assertEqual(self.client.get("/api/summoners/mainguy-na1/matches?page=x").status_code, 400)

    def test_match_history_uses_a_bounded_number_of_queries(self):
        for i in range(10):
            self._add_match(f"NA1_{i}", i)
        with CaptureQueriesContext(connection) as queries:
            self.client.get("/api/summoners/mainguy-na1/matches")
        self.assertLess(len(queries), 10)

    def test_build_matches_skips_matches_without_summoner(self):
        from match_history.views import Images, _build_matches, _get_match_queryset
        self._add_match("NA1_1", 10, include_main=False)
        rows = _build_matches(self.main, _get_match_queryset(Summoner.objects.get(puuid="other0")), Images())
        self.assertEqual(rows, [])

    def test_viewing_a_stale_profile_refreshes_it_automatically(self):
        Summoner.objects.filter(pk="main").update(last_refreshed=timezone.now() - timedelta(hours=2))
        self._profile("mainguy-na1")
        self.update_delay.assert_called_once_with("main")
        self.assertIsNotNone(Summoner.objects.get(pk="main").last_viewed)
        # Reloading doesn't queue another refresh during the cooldown.
        self._profile("mainguy-na1")
        self.assertEqual(self.update_delay.call_count, 1)

    def test_viewing_a_fresh_profile_does_not_refresh(self):
        self._profile("mainguy-na1")
        self.update_delay.assert_not_called()

    def test_healthz(self):
        response = self.client.get(reverse("match_history:healthz"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"database": "ok", "cache": "ok"})

    def test_update_cooldown_is_per_summoner_not_per_session(self):
        self.assertEqual(self.client.post("/api/summoners/main/update").status_code, 202)
        self.client.cookies.clear()
        response = self.client.post("/api/summoners/main/update")
        self.assertEqual(response.status_code, 429)
        self.assertGreater(response.json()["remainingCooldown"], 0)
        self.assertEqual(self.client.post("/api/summoners/ghost/update").status_code, 404)
        self.assertEqual(self.client.get("/api/summoners/main/update").status_code, 405)

    def test_update_requires_csrf_token(self):
        client = self.client_class(enforce_csrf_checks=True)
        self.assertEqual(client.post("/api/summoners/main/update").status_code, 403)
        client.get("/api/summoners/mainguy-na1")  # sets the cookie, as the frontend does
        token = client.cookies["csrftoken"].value
        self.assertEqual(client.post("/api/summoners/main/update", HTTP_X_CSRFTOKEN=token).status_code, 202)

    def test_task_progress(self):
        with patch("match_history.views.Progress") as progress:
            progress.return_value.get_info.return_value = {
                "state": "PROGRESS", "complete": False, "success": None,
                "progress": {"current": 3, "total": 10, "percent": 30}}
            data = self.client.get("/api/tasks/abc").json()
        self.assertEqual((data["state"], data["current"], data["total"], data["percent"]), ("PROGRESS", 3, 10, 30))

    def test_unknown_summoner_is_cached_as_not_found(self):
        self.assertEqual(self._profile("nobody-na1").status_code, 404)
        self.assertEqual(self._profile("nobody-na1").status_code, 404)
        self.assertEqual(self.riot.calls, 1)

    def test_expired_api_key_shows_riot_unavailable(self):
        self.riot.error = riot_error(401)
        response = self._profile("somebody-na1")
        self.assertEqual(response.status_code, 503)
        self.assertIn("try again in a few minutes", response.json()["error"])
        self.assertIsNone(cache.get("summoner-miss-somebody-na1"))  # not remembered as "not found"
        # ...and Riot isn't asked again for a minute.
        self._profile("other-na1")
        self.assertEqual(self.riot.calls, 1)

    def test_known_player_is_still_shown_when_riot_is_down(self):
        Summoner.objects.filter(pk="main").update(name_checked_at=None)  # would normally be re-checked
        self.riot.error = riot_error(503)
        self.assertEqual(self._profile("mainguy-na1").status_code, 200)

    def test_new_lookups_are_rate_limited_per_ip(self):
        codes = [self._profile(f"name{i}-na1").status_code for i in range(12)]
        self.assertEqual(codes[:10], [404] * 10)
        self.assertEqual(codes[10:], [429, 429])
        # Players already confirmed in the database are still served.
        self.assertEqual(self._profile("mainguy-na1").status_code, 200)

    def test_invalid_riot_ids_never_reach_riot(self):
        for riot_id in ["x" * 40 + "-na1", "name-NA1!!", "name-" + "t" * 9]:
            self.assertEqual(self._profile(riot_id).status_code, 400, riot_id)
        self.assertEqual(self._profile("notag").status_code, 404)  # no route without a tag
        self.assertEqual(self.riot.calls, 0)

    def test_new_summoner_starts_import(self):
        self.riot.accounts["new"] = ("New Player", "NA1")
        data = self._profile("New Player-NA1").json()
        self.assertEqual((data["status"], data["taskId"], data["summoner"]["slug"]), ("importing", "task-1", "newplayer-na1"))
        self.process_delay.assert_called_once_with("new")
        saved = Summoner.objects.get(puuid="new")
        self.assertEqual((saved.game_name, saved.task_id), ("New Player", "task-1"))
        self.assertTrue(saved.being_parsed)

    def test_teammate_with_partial_history_gets_a_full_import(self):
        Summoner.objects.create(puuid="mate", game_name="Mate", tag_line="NA1", normalized_game_name="mate",
                                normalized_tag_line="na1")
        self.riot.accounts["mate"] = ("Mate", "NA1")
        self._profile("mate-na1")
        self.process_delay.assert_called_once_with("mate")

    def test_champions_uses_latest_patch(self):
        ChampionStatsPatch.objects.create(champion=self.aatrox, patch="14.9", total_played=5, total_wins=1)
        ChampionStatsPatch.objects.create(champion=self.aatrox, patch="14.17", total_played=8, total_wins=6)
        ChampionStatsPatch.objects.create(champion=self.ahri, patch="14.17", total_played=2, total_wins=0)
        data = self.client.get("/api/champions").json()
        self.assertEqual(data["patch"], "14.17")
        self.assertEqual([r["champion"]["id"] for r in data["champions"]], ["Aatrox", "Ahri"])
        self.assertEqual((data["champions"][0]["games"], data["champions"][0]["winrate"]), (8, 75.0))
        self.assertEqual(data["champions"][0]["pickrate"], 800.0)  # 8 picks in 10 champion slots = 1 game

    def test_unknown_urls_return_json_404(self):
        response = self.client.get("/api/nope")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"error": "Not found"})


class IdentityTests(StaticDataMixin, TestCase):
    """Renames and API-key changes (see util/identity.py)."""

    def setUp(self):
        cache.clear()
        self.create_static_data()
        self.riot = FakeRiot()
        patcher = patch("match_history.util.identity.SummonerManager", return_value=self.riot)
        self.addCleanup(patcher.stop)
        patcher.start()
        patcher = patch("match_history.views.get_current_patch", return_value="14.17.1")
        self.addCleanup(patcher.stop)
        patcher.start()
        for target in ("match_history.tasks.process_matches.delay", "match_history.tasks.update_matches.delay"):
            patcher = patch(target)
            self.addCleanup(patcher.stop)
            patcher.start().return_value.task_id = "t"

    def _player(self, puuid, name, tag="NA1", **extra):
        return Summoner.objects.create(puuid=puuid, game_name=name, tag_line=tag,
                                       normalized_game_name=name.replace(" ", "").lower(),
                                       normalized_tag_line=tag.lower(), full_import_done=True, **extra)

    def _game(self, match_id, summoner, champion=None, win=True, kills=5):
        match = Match.objects.create(match_id=match_id, game_start=datetime.now(dt_timezone.utc),
                                     game_duration=1200, game_mode="ARAM", game_version="14.17.1", winner=100)
        Participant.objects.create(match=match, summoner=summoner, champion=champion or self.aatrox, kills=kills,
                                   deaths=1, assists=1, creep_score=10, team=100, win=win, game_name=summoner.game_name,
                                   spell1=self.snowball, spell2=self.flash)
        AccountStats.objects.update_or_create(summoner=summoner, year=2026, defaults={})
        AccountStats.objects.filter(summoner=summoner, year=2026).update(
            total_played=F("total_played") + 1, total_wins=F("total_wins") + int(win), total_kills=F("total_kills") + kills)
        return match

    def test_old_name_redirects_to_new_name(self):
        self._player("p1", "Old Name")
        self.riot.accounts["p1"] = ("New Name", "NA1")
        response = self.client.get("/api/summoners/oldname-na1")
        self.assertEqual(response.json()["summoner"]["slug"], "newname-na1")  # the frontend moves to this URL
        self.assertEqual(Summoner.objects.get(pk="p1").game_name, "New Name")

    def test_name_taken_over_by_another_player_shows_the_new_owner(self):
        self._player("p1", "Cool Name", name_checked_at=timezone.now() - timedelta(days=3))
        self.riot.accounts["p1"] = ("Renamed", "NA1")
        self.riot.accounts["p2"] = ("Cool Name", "NA1")
        response = self.client.get("/api/summoners/coolname-na1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["summoner"]["puuid"], "p2")
        # The previous owner can't be found by that name any more, and their rows are untouched.
        self.assertEqual(Summoner.objects.get(pk="p1").normalized_game_name, "renamed")
        self.assertEqual(list(Summoner.objects.filter(normalized_game_name="coolname").values_list("pk", flat=True)),
                         ["p2"])

    def test_api_key_change_merges_old_row_into_new_puuid(self):
        old = self._player("old-key-puuid", "Main Guy", last_viewed=timezone.now())
        self._game("NA1_1", old, win=True, kills=7)
        self._game("NA1_2", old, win=False, kills=3)
        self.riot.old_key_puuids.add("old-key-puuid")
        self.riot.accounts["new-key-puuid"] = ("Main Guy", "NA1")

        response = self.client.get("/api/summoners/mainguy-na1")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Summoner.objects.filter(pk="old-key-puuid").exists())
        new = Summoner.objects.get(pk="new-key-puuid")
        self.assertTrue(new.full_import_done)
        self.assertEqual(Participant.objects.filter(summoner=new).count(), 2)
        stats = AccountStats.objects.get(summoner=new, year=2026)
        self.assertEqual((stats.total_played, stats.total_wins, stats.total_kills), (2, 1, 10))

    def test_same_name_different_live_player_is_not_merged(self):
        self._player("p1", "Shared")
        self.riot.accounts["p1"] = ("Moved On", "NA1")   # readable puuid, just renamed
        self.riot.accounts["p2"] = ("Shared", "NA1")
        from match_history.util.identity import resolve_riot_id
        self.assertEqual(resolve_riot_id("shared", "na1", self.riot).pk, "p2")
        self.assertTrue(Summoner.objects.filter(pk="p1").exists())

    def test_import_with_old_key_puuid_migrates_and_continues(self):
        old = self._player("old-key-puuid", "Main Guy", being_parsed=True)
        self.riot.accounts["new-key-puuid"] = ("Main Guy", "NA1")
        calls = []

        class FakeMatchManager:
            def __init__(self, platform, region, summoner):
                self.summoner = summoner

            def process_matches(self, progress_recorder=None):
                calls.append(self.summoner.pk)
                if self.summoner.pk == "old-key-puuid":
                    raise PuuidInvalid(self.summoner.pk)

        with patch("match_history.tasks.MatchManager", FakeMatchManager), \
                patch("match_history.util.populate_data.SummonerManager", return_value=self.riot), \
                patch("match_history.util.identity.SummonerManager", return_value=self.riot):
            process_matches.apply(args=[old.pk]).get()
        self.assertEqual(calls, ["old-key-puuid", "new-key-puuid"])
        self.assertFalse(Summoner.objects.filter(pk="old-key-puuid").exists())
        self.assertFalse(Summoner.objects.get(pk="new-key-puuid").being_parsed)

    def test_refresh_names_job_updates_renamed_and_migrates_old_key_players(self):
        now = timezone.now()
        self._player("renamed", "Before", last_viewed=now)
        self._player("old-key", "Stable", last_viewed=now)
        self.riot.accounts["renamed"] = ("After", "NA1")
        self.riot.old_key_puuids.add("old-key")
        self.riot.accounts["new-key"] = ("Stable", "NA1")
        with patch("match_history.tasks.SummonerManager", return_value=self.riot):
            self.assertEqual(refresh_names(), 2)
        self.assertEqual(Summoner.objects.get(pk="renamed").game_name, "After")
        self.assertTrue(Summoner.objects.filter(pk="new-key").exists())
        self.assertFalse(Summoner.objects.filter(pk="old-key").exists())


class RateLimiterTests(TestCase):
    def setUp(self):
        cache.clear()

    @override_settings(RIOT_RATE_LIMITS=[(3, 1), (5, 120)])
    def test_budget_is_shared_and_waits_for_the_next_window(self):
        waits = []
        clock = MagicMock()
        # Three requests fit in second 1000; the 4th waits, then goes through in second 1001.
        clock.time.side_effect = [1000.1, 1000.2, 1000.3, 1000.4, 1001.1]
        with patch("match_history.util.riot.time", clock):
            for _ in range(4):
                acquire(sleep=waits.append)
        self.assertEqual(len(waits), 1)
        self.assertAlmostEqual(waits[0], 0.65, places=2)

    @override_settings(RIOT_RATE_LIMITS=[(2, 120)])
    def test_web_requests_do_not_wait(self):
        acquire(block=False)
        acquire(block=False)
        with self.assertRaises(RiotBusy):
            acquire(block=False)
