#!/bin/sh
# Runs migrations once, then hands off to whatever the container was asked to
# run (gunicorn, a celery worker, or beat).
#
# Only the web container should migrate — set RUN_MIGRATIONS=1 there and leave
# it unset on worker/beat so three containers do not race the same migration.
set -e

if [ "$RUN_MIGRATIONS" = "1" ]; then
  echo "Applying migrations..."
  python manage.py migrate --noinput
fi

exec "$@"
