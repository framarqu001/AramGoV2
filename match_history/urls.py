from django.urls import path

from . import views

app_name = "match_history"
urlpatterns = [
    path("api/summoners/<str:game_name>-<str:tag>", views.summoner_profile, name="summoner"),
    path("api/summoners/<str:game_name>-<str:tag>/matches", views.summoner_matches, name="matches"),
    path("api/summoners/<str:puuid>/update", views.summoner_update, name="update"),
    path("api/tasks/<str:task_id>", views.task_progress, name="task"),
    path("api/champions", views.champions, name="champions"),
    path("healthz", views.healthz, name="healthz"),
]
