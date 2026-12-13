from django.apps import AppConfig


class MatchHistoryConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'match_history'
    # The current patch is looked up lazily (AramGoV2.util.current_patch.get_current_patch)
    # so that starting the app, running migrations or tests never depends on Data Dragon being up.
