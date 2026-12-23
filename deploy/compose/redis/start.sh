#!/bin/sh
# Start Redis with one ACL user per application (docs/redis-keys.md §2), each limited to its
# own key prefix and without dangerous commands (KEYS, FLUSHALL, CONFIG, ...). The default
# user is off. The ACL file is built from the environment into /tmp (a tmpfs) and holds only
# SHA-256 password hashes.
set -eu

ACL=/tmp/users.acl
umask 077
hash() { printf '%s' "$1" | sha256sum | cut -d' ' -f1; }
password_of() {
  # REDIS_PASSWORD_<APP>, with the application name upper-cased and '-' as '_'
  var="REDIS_PASSWORD_$(echo "$1" | tr 'a-z-' 'A-Z_')"
  eval "value=\${$var:-}"
  if [ -z "$value" ]; then echo "redis: $var is not set (see .env.example)" >&2; exit 1; fi
  printf '%s' "$value"
}

APP_RULES='-@all +@read +@write +@keyspace +@transaction +@connection +@hash +@string +@set +@sortedset +@list +@stream -@dangerous -scan'
{
  echo "user default off resetkeys -@all"
  echo "user healthcheck on #$(hash "${REDIS_HEALTHCHECK_PASSWORD:?set in .env}") resetkeys resetchannels -@all +ping"
  for app in passplan-ui passplan-executive passplan-administrator sim-clock \
             mission-planning command-control ground spacecraft; do
    echo "user $app on #$(hash "$(password_of "$app")") resetkeys ~$app:* resetchannels $APP_RULES"
  done
  # Read-only "inspector" for tests and operators (TC-59, design.md §6.8): lists every key,
  # its type and TTL, never a value; nothing else. Off unless REDIS_PASSWORD_INSPECTOR is set.
  if [ -n "${REDIS_PASSWORD_INSPECTOR:-}" ]; then
    echo "user inspector on #$(hash "$REDIS_PASSWORD_INSPECTOR") resetkeys ~* resetchannels -@all +scan +type +pttl +ttl +exists +dbsize"
  fi
} >"$ACL"

exec redis-server \
  --port 6379 \
  --dir /data \
  --appendonly yes \
  --appendfsync everysec \
  --save "" \
  --aclfile "$ACL" \
  --protected-mode no \
  --maxmemory 96mb \
  --maxmemory-policy noeviction
