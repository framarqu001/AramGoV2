import os

from celery import Celery
from celery.signals import worker_ready

# Set the default Django settings module for the 'celery' program.
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'AramGoV2.settings')

app = Celery('AramGoV2')

# Using a string here means the worker doesn't have to serialize
# the configuration object to child processes.
# - namespace='CELERY' means all celery-related configuration keys
#   should have a `CELERY_` prefix.
app.config_from_object('django.conf:settings', namespace='CELERY')

# Load task modules from all registered Django apps.
app.autodiscover_tasks()


@worker_ready.connect
def recover_on_startup(sender, **kwargs):
    """After a deploy or crash, restart interrupted imports and load a new patch's assets right away
    instead of waiting for the first scheduled run."""
    # The countdown gives the web container time to finish migrations on a deploy.
    sender.app.send_task('match_history.tasks.recover_stuck_imports', countdown=60)
    sender.app.send_task('match_history.tasks.refresh_assets', countdown=60)