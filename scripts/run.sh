#!/bin/sh

set -e

python manage.py wait_for_db
python manage.py collectstatic --noinput
python manage.py migrate
# Asset refresh needs Data Dragon; a failure here should not stop the site from starting.
python manage.py populate_assets --if-changed || echo "populate_assets failed, continuing with existing assets"

uwsgi --socket :9000 --workers 4 --master --enable-threads --module AramGoV2.wsgi