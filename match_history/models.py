import pytz
from django.db import models
from django.urls import reverse
from django.utils import timezone

from AramGoV2.util.current_patch import get_current_patch


def patch_sort_key(patch: str):
    """Sort key for patch strings such as '14.9' and '14.17' (plain string sorting gets them wrong)."""
    parts = []
    for piece in patch.split('.'):
        parts.append(int(piece) if piece.isdigit() else 0)
    return tuple(parts)


class Champion(models.Model):
    champion_id = models.CharField(primary_key=True, max_length=100)
    name = models.CharField(max_length=100)
    title = models.CharField(max_length=200)
    image_path = models.CharField(max_length=100)
    splash_image_path = models.CharField(max_length=100)

    def get_url(self):
        patch = get_current_patch()
        return f"https://ddragon.leagueoflegends.com/cdn/{patch}/img/champion/{self.image_path}"

    def get_splash_url(self):
        return f"https://ddragon.leagueoflegends.com/cdn/img/champion/splash/{self.splash_image_path}"

    def __str__(self):
        return self.name


class Item(models.Model):
    item_id = models.CharField(max_length=255, primary_key=True)
    name = models.CharField(max_length=255)
    image_path = models.CharField(max_length=255)

    def get_url(self):
        patch = get_current_patch()
        return f"https://ddragon.leagueoflegends.com/cdn/{patch}/img/item/{self.image_path}"

    def __str__(self):
        return self.name


class ProfileIcon(models.Model):
    profile_id = models.CharField(primary_key=True, max_length=100)
    image_path = models.CharField(max_length=100)

    def get_url(self):
        patch = get_current_patch()
        return f"https://ddragon.leagueoflegends.com/cdn/{patch}/img/profileicon/{self.image_path}"

    def __str__(self):
        return self.profile_id


class SummonerSpell(models.Model):
    spell_id = models.IntegerField(primary_key=True)
    name = models.CharField(max_length=100)
    image_path = models.CharField(max_length=100)

    def get_url(self):
        patch = get_current_patch()
        return f"https://ddragon.leagueoflegends.com/cdn/{patch}/img/spell/{self.image_path}"

    def __str__(self):
        return f"{self.name} {self.spell_id}"


class Rune(models.Model):
    rune_id = models.IntegerField(primary_key=True)
    name = models.CharField(max_length=100)
    image_path = models.CharField(max_length=100)

    def get_url(self):
        return f"https://ddragon.leagueoflegends.com/cdn/img/{self.image_path}"


class Summoner(models.Model):
    puuid = models.CharField(max_length=100, primary_key=True)
    game_name = models.CharField(max_length=50, blank=True, default="")
    normalized_game_name = models.CharField(max_length=50, blank=True, default="")
    summoner_name = models.CharField(max_length=50, blank=True, default="")
    tag_line = models.CharField(max_length=10, blank=True, default="")
    normalized_tag_line = models.CharField(max_length=50, blank=True, default="")
    summoner_level = models.IntegerField(blank=True, null=True)
    profile_icon = models.ForeignKey(ProfileIcon, on_delete=models.SET_NULL, blank=True, null=True)
    last_updated = models.DateTimeField(null=True, blank=True)
    task_id = models.CharField(max_length=100, blank=True, null=True)
    being_parsed = models.BooleanField(default=False)
    parsed_matches = models.IntegerField(default=False)
    total_matches = models.IntegerField(default=0)
    # Automation bookkeeping: when someone last looked at the profile, when we last pulled new games,
    # and when the current import started (so stuck imports can be found and restarted).
    last_viewed = models.DateTimeField(null=True, blank=True)
    last_refreshed = models.DateTimeField(null=True, blank=True)
    parse_started_at = models.DateTimeField(null=True, blank=True)
    # True once their whole ARAM history was imported. Players first seen as someone's teammate only
    # have the games they shared, so their stats are partial until a full import runs.
    full_import_done = models.BooleanField(default=False)
    # When game_name/tag_line were last confirmed with Riot. Riot IDs can change; the puuid is the identity.
    name_checked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=['normalized_game_name', 'normalized_tag_line'], name='summoner_riot_id_idx'),
            models.Index(fields=['being_parsed', 'parse_started_at'], name='summoner_parsing_idx'),
            models.Index(fields=['last_viewed'], name='summoner_last_viewed_idx'),
        ]

    def get_matches_queryset(self):
        return Match.objects.filter(participants__summoner=self)

    def get_url(self):
        if self.game_name and self.tag_line:
            return reverse('match_history:details', args=[self.game_name, self.tag_line])
        return None

    def get_full_name(self):
        return f"{self.game_name}#{self.tag_line}"
    
    def __str__(self):
        return f"Summoner:{self.game_name} {self.puuid}"


class Match(models.Model):
    BLUE_TEAM = 100
    RED_TEAM = 200

    WINNER_CHOICES = [
        (BLUE_TEAM, 'Blue Win'),
        (RED_TEAM, 'Red Win'),
    ]

    match_id = models.CharField(primary_key=True, max_length=30)
    game_start = models.DateTimeField()
    game_duration = models.IntegerField()
    game_mode = models.CharField(max_length=50)
    game_version = models.CharField(max_length=50)
    winner = models.IntegerField(choices=WINNER_CHOICES)

    def get_patch(self):
        return '.'.join(self.game_version.split('.')[:2])

    def get_duration(self):
        minutes = self.game_duration // 60
        seconds = self.game_duration % 60
        return f"{minutes}:{seconds:02d}"

    def get_minutes(self):
        return self.game_duration // 60

    def get_participants(self):
        return self.participants.select_related("match").all()

    def get_time_diff(self):
        la_timezone = pytz.timezone('America/Los_Angeles')

        now = timezone.now().astimezone(la_timezone)
        game_start_la = self.game_start.astimezone(la_timezone)

        difference = now - game_start_la
        seconds = difference.total_seconds()
        minutes = seconds // 60
        hours = seconds // 3600
        days = seconds // 86400

        if minutes < 60:
            return f"{int(minutes)} minutes ago"
        elif hours < 24:
            return f"{int(hours)} hours ago"
        elif days < 30:
            return f"{int(days)} days ago"
        else:
            return self.game_start.strftime('%m-%d-%Y')

    def __str__(self):
        return self.match_id

    class Meta:
        ordering = ['-game_start']
        indexes = [
            models.Index(fields=['-game_start'], name='match_game_start_idx'),
        ]


class Participant(models.Model):
    BLUE_TEAM = 100
    RED_TEAM = 200

    TEAM_CHOICES = [
        (BLUE_TEAM, 'Blue Team'),
        (RED_TEAM, 'Red Team'),
    ]
    # A match has many participants. Participants belong to one match.
    match = models.ForeignKey(Match, on_delete=models.CASCADE, related_name='participants')
    # A Summoner can be a participant in multiple matches.
    summoner = models.ForeignKey(Summoner, on_delete=models.CASCADE, related_name='participants')
    champion = models.ForeignKey(Champion, on_delete=models.CASCADE, related_name='participants')
    kills = models.IntegerField()
    deaths = models.IntegerField()
    assists = models.IntegerField()
    spell1 = models.ForeignKey(SummonerSpell, on_delete=models.CASCADE, related_name='participants_spell1')
    spell2 = models.ForeignKey(SummonerSpell, on_delete=models.CASCADE, related_name='participants_spell2')
    rune1 = models.ForeignKey(Rune, on_delete=models.CASCADE, related_name='participants_rune1', blank=True, null=True)
    rune2 = models.ForeignKey(Rune, on_delete=models.CASCADE, related_name='participants_rune2', blank=True, null=True)
    creep_score = models.IntegerField()
    item1 = models.ForeignKey(Item, on_delete=models.SET_NULL, blank=True, null=True, related_name="participants_item1")
    item2 = models.ForeignKey(Item, on_delete=models.SET_NULL, blank=True, null=True, related_name="participants_item2")
    item3 = models.ForeignKey(Item, on_delete=models.SET_NULL, blank=True, null=True, related_name="participants_item3")
    item4 = models.ForeignKey(Item, on_delete=models.SET_NULL, blank=True, null=True, related_name="participants_item4")
    item5 = models.ForeignKey(Item, on_delete=models.SET_NULL, blank=True, null=True, related_name="participants_item5")
    item6 = models.ForeignKey(Item, on_delete=models.SET_NULL, blank=True, null=True, related_name="participants_item6")
    team = models.IntegerField(choices=TEAM_CHOICES)
    win = models.BooleanField()
    game_name = models.CharField(max_length=50)

    class Meta:
        indexes = [
            # Every profile page joins participants by summoner, then by match.
            models.Index(fields=['summoner', 'match'], name='participant_summoner_match_idx'),
        ]

    def match_result(self):
        if self.win:
            return "Victory"
        return "Defeat"

    def __str__(self):
        return f"{self.game_name} playing {self.champion} in match {self.match}"


class SummonerChampionStats(models.Model):
    summoner = models.ForeignKey(Summoner, on_delete=models.CASCADE, related_name='champion_stats')
    champion = models.ForeignKey(Champion, on_delete=models.CASCADE, related_name='summoner_stats')
    total_played = models.IntegerField(default=0)
    duration_played = models.IntegerField(default=0)  # in seconds
    total_creep_score = models.IntegerField(default=0)
    total_wins = models.IntegerField(default=0)
    total_losses = models.IntegerField(default=0)
    total_kills = models.IntegerField(default=0)
    total_deaths = models.IntegerField(default=0)
    total_assists = models.IntegerField(default=0)
    year = models.IntegerField(default=2024)

    class Meta:
        unique_together = ('summoner', 'champion', 'year')

    def win_rate(self):
        return (self.total_wins / self.total_played) * 100 if self.total_played > 0 else 0

    def __str__(self):
        return f"stats for {self.summoner.game_name}:{self.champion.name} in {self.year}"


class AccountStats(models.Model):
    summoner = models.ForeignKey(Summoner, on_delete=models.CASCADE, related_name='account_stats')
    total_played = models.IntegerField(default=0)
    total_wins = models.IntegerField(default=0)
    total_losses = models.IntegerField(default=0)
    total_kills = models.IntegerField(default=0)
    total_deaths = models.IntegerField(default=0)
    total_assists = models.IntegerField(default=0)
    snowballs_thrown = models.IntegerField(default=0)
    snowball_hits = models.IntegerField(default=0)
    year = models.IntegerField(default=2024)

    class Meta:
        unique_together = ('summoner', 'year')

    def __str__(self):
        return f"Account stats for {self.summoner}"
    
    def get_snowball_percent(self):
        hit_rate = (self.snowball_hits / self.snowballs_thrown * 100) if self.snowballs_thrown > 0 else 0
        return  f"{int(round(hit_rate))}%"


class ChampionStatsPatch(models.Model):
    champion = models.ForeignKey(Champion, on_delete=models.CASCADE, related_name='stats')
    patch = models.CharField(max_length=10)
    total_played = models.IntegerField(default=0)
    total_wins = models.IntegerField(default=0)
    total_losses = models.IntegerField(default=0)

    class Meta:
        unique_together = ('champion', 'patch')
        indexes = [models.Index(fields=['patch'], name='champstats_patch_idx')]

    def __str__(self):
        return f"Stats {self.champion}:{self.patch}"
