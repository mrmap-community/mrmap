#!/bin/sh
RED='\033[0;31m'
GREEN='\033[0;32m'
NOCOLOR='\033[0m'
if ! /opt/mrmap/.bash_scripts/wait_db.sh; then
  printf "${RED}database never started accepting connections - giving up${NOCOLOR}\n"
  exit 1
fi

if [[ $(hostname -s) = *backend* ]]; then 
  # migrate is the true readiness test (#901): the pg_isready probe above can
  # pass and the server can still refuse the next connection a moment later,
  # so retry a bounded number of times before letting the container exit.
  MIGRATE_ATTEMPTS="${MIGRATE_ATTEMPTS:-5}"
  MIGRATE_RETRY_DELAY="${MIGRATE_RETRY_DELAY:-10}"
  attempt=1
  while true; do
    echo "django migrate (attempt $attempt/$MIGRATE_ATTEMPTS)"
    if python manage.py migrate; then
      printf "${GREEN}database migrations applied${NOCOLOR}\n"
      break
    fi
    if [ "$attempt" -ge "$MIGRATE_ATTEMPTS" ]; then
      printf "${RED}failed to migrate database after $attempt attempts${NOCOLOR}\n"
      exit 1
    fi
    printf "${RED}migrate failed, retrying in ${MIGRATE_RETRY_DELAY}s${NOCOLOR}\n"
    attempt=$((attempt + 1))
    sleep "$MIGRATE_RETRY_DELAY"
  done
fi

# Startup banner: compact monochrome "MR. MAP" block wordmark (see mrmap_wordmark.py).
# The pre-rendered file keeps container start free of any runtime dependency; the
# plain fallback below only shows if the file is missing.
if ! cat /opt/mrmap/.bash_scripts/mrmap_wordmark.txt 2>/dev/null; then
  echo 'MrMap is ready.'
fi
echo 'Application server is starting now.'

exec "$@"
