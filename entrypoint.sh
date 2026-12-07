#!/bin/sh
set -e

# Set defaults
PUID=${PUID:-1000}
PGID=${PGID:-100}
UMASK=${UMASK:-0002}
COLUMNS=${COLUMNS:-160}
export COLUMNS

# Validate UMASK
case "$UMASK" in
  [0-7][0-7][0-7][0-7]) ;;
  *) echo "❌ Invalid UMASK: $UMASK"; exit 1 ;;
esac

echo "🔐 Applying UMASK: $UMASK"
umask "$UMASK"

# Create group if it doesn't exist
if ! getent group "$PGID" >/dev/null; then
  echo "👥 Creating group with GID $PGID"
  addgroup --gid "$PGID" appgroup
fi

# Create user if it doesn't exist
if ! getent passwd "$PUID" >/dev/null; then
  echo "👤 Creating user with UID $PUID"
  adduser --uid "$PUID" --gid "$PGID" --disabled-password --gecos "" appuser
fi

echo "📁 Setting ownership for /app /config /scripts /logs"
chown -R "$PUID:$PGID" /app /config /scripts /logs || true

echo "🛠️ Checking and populating /config..."
if [ -z "$(ls -A /config 2>/dev/null)" ]; then
  echo "📁 /config is empty, copying default config from /app/config..."
  cp -rv /app/config/. /config/
else
  echo "✅ /config already populated"
fi

echo "🛠️ Checking and populating /scripts..."
if [ -z "$(ls -A /scripts 2>/dev/null)" ]; then
  echo "📁 /scripts is empty, copying default scripts from /app/scripts..."
  cp -rv /app/scripts/* /scripts/
else
  echo "✅ /scripts already populated"
fi

echo "🔄 Updating /scripts/plexkodijellyfinsync.py from bundled image..."
cp -f /app/scripts/plexkodijellyfinsync.py /scripts/plexkodijellyfinsync.py
chown "$PUID:$PGID" /scripts/plexkodijellyfinsync.py

echo "🚀 Starting Flask webhook server in background..."
su appuser -c "umask $UMASK && exec python3 /app/scripts/flask-webhook.py" &
flask_pid=$!
main_pid=$$
(
  startup_checks=0
  failed_checks=0
  while kill -0 "$flask_pid" 2>/dev/null; do
    if curl -fsS --max-time 3 http://127.0.0.1:5000/healthz >/dev/null 2>&1; then
      failed_checks=0
    elif [ "$startup_checks" -ge 6 ]; then
      failed_checks=$((failed_checks + 1))
      if [ "$failed_checks" -ge 3 ]; then break; fi
    fi
    startup_checks=$((startup_checks + 1))
    sleep 5
  done
  echo "❌ Flask webhook server stopped responding; restarting container"
  kill -TERM "$main_pid"
) &
watchdog_pid=$!
trap 'kill "$watchdog_pid" "$flask_pid" 2>/dev/null || true' EXIT

echo "🔁 Starting main sync loop every 15 minutes..."
while true; do
  if ! su appuser -c "umask $UMASK && python3 /scripts/plexkodijellyfinsync.py"; then
    echo "❌ Scheduled sync failed; retrying at the next interval"
  fi
  sleep 900
done

wait
