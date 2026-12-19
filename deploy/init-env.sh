#!/bin/sh
# Run from the repository root. Safe to re-run; never changes an existing file.
set -eu

test -f docker-compose.yml || {
  echo "Please run sh deploy/init-env.sh from the repository root." >&2
  exit 1
}

target=.env.deploy
if [ -f "$target" ] && [ ! -L "$target" ]; then
  echo "$target already exists; left unchanged."
  exit 0
fi

random_hex() {
  hex=$(od -An -N "$1" -tx1 /dev/urandom | tr -d '[:space:]')
  test "${#hex}" -eq "$(($1 * 2))" || return 1
  printf '%s' "$hex"
}

postgres_password=$(random_hex 24)
session_secret=$(random_hex 48)
data_encryption_key=$(random_hex 32)

# POSIX noclobber also protects against another instance creating the file.
umask 077
set -C
cat > "$target" <<EOF
LEDGER_ENV_FILE=.env.deploy
POSTGRES_PASSWORD=$postgres_password
SESSION_SECRET=$session_secret
DATA_ENCRYPTION_KEY=$data_encryption_key
COOKIE_SECURE=1
WEB_PORT_HOST=8080
EOF
echo "Created $target (keep it private and back up the encryption key)."
