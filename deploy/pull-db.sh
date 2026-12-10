#!/usr/bin/env bash
# Copy the server database down to the LOCAL development database, replacing local data.
# The server stays running and untouched (`pg_dump` takes a consistent read-only snapshot).
# Run on your own machine:
#   deploy/pull-db.sh [--yes] USER@SERVER [SSH_KEY_FILE]
# Environment overrides: REMOTE_DIR (repository folder on the server, default jobfacts),
# SSH_CMD (program used to reach the server, default ssh).
set -euo pipefail

YES=0
if [ "${1:-}" = "--yes" ] || [ "${1:-}" = "-y" ]; then
	YES=1
	shift
fi

TARGET="${1:?usage: deploy/pull-db.sh [--yes] USER@SERVER [SSH_KEY_FILE]}"
KEY="${2:-}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REMOTE_DIR="${REMOTE_DIR:-jobfacts}"
SSH_CMD="${SSH_CMD:-ssh}"
opts=()
[ -n "$KEY" ] && opts=(-i "$KEY")

if [ "$YES" != 1 ]; then
	echo "This REPLACES your LOCAL database with a snapshot of $TARGET's server database."
	echo "The server stays running and untouched. Any local-only changes will be lost."
	read -r -p "Type 'overwrite' to continue: " answer
	[ "$answer" = "overwrite" ] || { echo "cancelled"; exit 1; }
fi

dump="$(mktemp --suffix=.dump)"
cleanup() {
	rm -f "$dump"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

echo "1/4 dumping the server database (read-only snapshot)"
# shellcheck disable=SC2016 # variables expand inside the server's db container
"$SSH_CMD" "${opts[@]}" "$TARGET" "set -euo pipefail; cd $REMOTE_DIR
if docker info >/dev/null 2>&1; then
  deploy/dc exec -T db sh -c 'pg_dump -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -Fc'
else
  sudo deploy/dc exec -T db sh -c 'pg_dump -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -Fc'
fi" >"$dump"
[ -s "$dump" ] || { echo "the server dump is empty" >&2; exit 1; }

echo "2/4 starting local database ($(du -h "$dump" | cut -f1) dump)"
(cd "$ROOT" && docker compose up -d db --wait)

echo "3/4 restoring into the local database"
(
	cd "$ROOT"
	docker compose exec -T db psql -U jobfacts -d postgres -v ON_ERROR_STOP=1 \
		-c "DROP DATABASE IF EXISTS jobfacts WITH (FORCE)" -c "CREATE DATABASE jobfacts"
	docker compose exec -T db pg_restore -U jobfacts -d jobfacts --no-owner --exit-on-error <"$dump"
)

echo "4/4 applying local migrations"
if [ -x "$ROOT/.venv/bin/jobfacts" ]; then
	"$ROOT/.venv/bin/jobfacts" migrate
elif command -v uv >/dev/null 2>&1; then
	uv run --directory "$ROOT" jobfacts migrate
else
	echo "skipped local migrate (no .venv/bin/jobfacts or uv found)"
fi
echo "done: local database synced from $TARGET."
