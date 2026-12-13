from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import MagicMock, patch

import requests
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from riotwatcher import ApiError

from AramGoV2.util import current_patch
from match_history.models import (
    AccountStats, Champion, ChampionStatsPatch, Item, Match, Participant, Summoner, SummonerChampionStats,
    SummonerSpell,
)
from match_history.tasks import process_matches
from match_history.util.populate_data import MatchManager, _convert_stamp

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

    def test_unknown_champion_is_skipped_not_fatal(self):
        self.participants[3]["championName"] = "BrandNewChamp"
        self.manager._save_match("NA1_1", make_match_info("NA1_1", self.participants))
        self.assertEqual(Participant.objects.filter(match_id="NA1_1").count(), 9)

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
                                            normalized_game_name="mainguy", normalized_tag_line="na1")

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
    def test_expired_api_key_is_not_cached_as_not_found(self, mock_manager):
        mock_manager.return_value.create_summoner.side_effect = ApiError("401", response=MagicMock(status_code=401))
        url = reverse("match_history:details", args=["somebody", "na1"])
        self.client.get(url)
        self.client.get(url)
        self.assertEqual(mock_manager.return_value.create_summoner.call_count, 2)

    @patch("match_history.views.process_matches")
    @patch("match_history.views.SummonerManager")
    def test_new_summoner_starts_import(self, mock_manager, mock_task):
        new = Summoner.objects.create(puuid="new", game_name="New", tag_line="NA1", normalized_game_name="new",
                                      normalized_tag_line="na1", being_parsed=True)
        Summoner.objects.filter(pk=new.pk).update(normalized_game_name="")  # not findable by name yet
        mock_manager.return_value.create_summoner.return_value = new
        mock_task.delay.return_value.task_id = "task-1"
        response = self.client.get(reverse("match_history:details", args=["new", "na1"]))
        self.assertEqual(response.status_code, 200)
        mock_task.delay.assert_called_once_with("new")
        self.assertEqual(Summoner.objects.get(puuid="new").task_id, "task-1")

    @patch("match_history.views.update_matches")
    def test_update_cooldown_is_per_summoner_not_per_session(self, mock_task):
        mock_task.delay.return_value.id = "t"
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

    def test_summoner_search_with_bad_input_is_404(self):
        response = self.client.post(reverse("match_history:summoner"), {"full_name": "no tag here"})
        self.assertEqual(response.status_code, 404)
