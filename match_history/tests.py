import io
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import MagicMock, patch

import requests
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from riotwatcher import ApiError

from AramGoV2.util import current_patch
from match_history.models import (
    AccountStats, Champion, ChampionStatsPatch, Item, Match, Participant, ProfileIcon, Rune, Summoner,
    SummonerChampionStats, SummonerSpell,
)
from match_history.tasks import process_matches, recover_stuck_imports, refresh_active_summoners
from match_history.util.populate_data import MatchManager, _convert_stamp
from match_history.util.riot import RiotAuthError, call_riot

GAME_START_MS = 1_725_000_000_000  # 2024-08-30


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
                                            last_refreshed=timezone.now())
        # Never run real imports from view tests.
        self.update_delay = self._patch("match_history.tasks.update_matches.delay")
        self.update_delay.return_value.id = "update-task"
        self.process_delay = self._patch("match_history.tasks.process_matches.delay")
        self.process_delay.return_value.task_id = "task-1"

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

    def test_details_page_renders(self):
        self._add_match("NA1_1", 10)
        self._add_match("NA1_2", 20)
        AccountStats.objects.create(summoner=self.main, total_played=2, total_wins=2, total_kills=2,
                                    total_deaths=2, total_assists=2, year=2024)
        response = self.client.get(reverse("match_history:details", args=["Main Guy", "NA1"]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["matches"]), 2)
        games_played, recent = response.context["recent_list"]
        self.assertEqual(games_played, 2)
        self.assertEqual({r["participant"].puuid for r in recent}, {"mate1", "mate2", "mate3", "mate4"})
        self.assertEqual(recent[0]["total_wins"], 2)

    def test_build_match_rows_skips_matches_without_summoner(self):
        from match_history.views import _build_match_rows, _get_match_queryset
        self._add_match("NA1_1", 10, include_main=False)
        rows = _build_match_rows(self.main, _get_match_queryset(Summoner.objects.get(puuid="other0")))
        self.assertEqual(rows, [])

    @patch("match_history.views.SummonerManager")
    def test_unknown_summoner_is_cached_as_not_found(self, mock_manager):
        mock_manager.return_value.create_summoner.side_effect = ApiError("404", response=MagicMock(status_code=404))
        url = reverse("match_history:details", args=["nobody", "na1"])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(mock_manager.return_value.create_summoner.call_count, 1)

    @patch("match_history.views.SummonerManager")
    def test_expired_api_key_shows_riot_unavailable_page(self, mock_manager):
        mock_manager.return_value.create_summoner.side_effect = ApiError("401", response=MagicMock(status_code=401))
        url = reverse("match_history:details", args=["somebody", "na1"])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 503)
        self.assertContains(response, "try again in a few minutes", status_code=503)
        # Not remembered as "not found": once the outage window passes, the lookup is retried.
        self.assertIsNone(cache.get("summoner-miss-somebody-na1"))
        cache.delete("riot-api-down")
        self.client.get(url)
        self.assertEqual(mock_manager.return_value.create_summoner.call_count, 2)

    @patch("match_history.views.SummonerManager")
    def test_riot_outage_stops_further_api_calls_briefly(self, mock_manager):
        mock_manager.return_value.create_summoner.side_effect = ApiError("403", response=MagicMock(status_code=403))
        self.client.get(reverse("match_history:details", args=["one", "na1"]))
        self.client.get(reverse("match_history:details", args=["two", "na1"]))
        self.assertEqual(mock_manager.return_value.create_summoner.call_count, 1)

    @patch("match_history.views.SummonerManager")
    def test_search_with_expired_key_shows_riot_unavailable_page(self, mock_manager):
        mock_manager.return_value.create_summoner.side_effect = ApiError("401", response=MagicMock(status_code=401))
        response = self.client.post(reverse("match_history:summoner"), {"full_name": "lowkeysavagé#NA1"})
        self.assertEqual(response.status_code, 503)

    @patch("match_history.views.SummonerManager")
    def test_new_lookups_are_rate_limited_per_ip(self, mock_manager):
        mock_manager.return_value.create_summoner.side_effect = ApiError("404", response=MagicMock(status_code=404))
        codes = [self.client.get(reverse("match_history:details", args=[f"name{i}", "na1"])).status_code
                 for i in range(12)]
        self.assertEqual(codes[:10], [404] * 10)
        self.assertEqual(codes[10:], [429, 429])
        # Players already in the database are still served.
        self.assertNotEqual(self.client.get(reverse("match_history:details", args=["mainguy", "na1"])).status_code, 429)

    def test_invalid_riot_ids_never_reach_riot(self):
        with patch("match_history.views.SummonerManager") as mock_manager:
            for full_name in ["no tag here", "a#b#c", "#NA1", "name#", "x" * 40 + "#NA1", "name#NA1!!"]:
                response = self.client.post(reverse("match_history:summoner"), {"full_name": full_name})
                self.assertEqual(response.status_code, 400, full_name)
            self.assertEqual(self.client.get(reverse("match_history:details", args=["x" * 40, "na1"])).status_code, 404)
            mock_manager.assert_not_called()

    @patch("match_history.views.SummonerManager")
    def test_new_summoner_starts_import(self, mock_manager):
        new = Summoner.objects.create(puuid="new", game_name="New", tag_line="NA1", normalized_game_name="new",
                                      normalized_tag_line="na1", being_parsed=True)
        Summoner.objects.filter(pk=new.pk).update(normalized_game_name="")  # not findable by name yet
        mock_manager.return_value.create_summoner.return_value = new
        response = self.client.get(reverse("match_history:details", args=["new", "na1"]))
        self.assertEqual(response.status_code, 200)
        self.process_delay.assert_called_once_with("new")
        saved = Summoner.objects.get(puuid="new")
        self.assertEqual(saved.task_id, "task-1")
        self.assertIsNotNone(saved.parse_started_at)

    def test_viewing_a_stale_profile_refreshes_it_automatically(self):
        Summoner.objects.filter(pk="main").update(last_refreshed=timezone.now() - timedelta(hours=2))
        self.client.get(reverse("match_history:details", args=["mainguy", "na1"]))
        self.update_delay.assert_called_once_with("main")
        self.assertIsNotNone(Summoner.objects.get(pk="main").last_viewed)
        # Reloading doesn't queue another refresh during the cooldown.
        self.client.get(reverse("match_history:details", args=["mainguy", "na1"]))
        self.assertEqual(self.update_delay.call_count, 1)

    def test_viewing_a_fresh_profile_does_not_refresh(self):
        self.client.get(reverse("match_history:details", args=["mainguy", "na1"]))
        self.update_delay.assert_not_called()

    def test_healthz(self):
        response = self.client.get(reverse("match_history:healthz"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"database": "ok", "cache": "ok"})

    def test_update_cooldown_is_per_summoner_not_per_session(self):
        url = reverse("match_history:update")
        self.assertEqual(self.client.post(url, {"summoner_id": "main"}).status_code, 202)
        self.client.cookies.clear()
        self.assertEqual(self.client.post(url, {"summoner_id": "main"}).status_code, 429)
        self.assertEqual(self.client.post(url, {"summoner_id": "ghost"}).status_code, 404)

    def test_champions_page_uses_latest_patch(self):
        ChampionStatsPatch.objects.create(champion=self.aatrox, patch="14.9", total_played=5)
        ChampionStatsPatch.objects.create(champion=self.aatrox, patch="14.17", total_played=7)
        response = self.client.get(reverse("match_history:champions"))
        self.assertEqual(response.context["patch"], "14.17")
        self.assertEqual(response.context["champion_query"][0][1][1], 7)

