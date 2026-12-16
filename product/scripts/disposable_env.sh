#!/usr/bin/env bash
# Disposable test environment for the product service image: run it with
# fake configuration, check it, then remove everything. Modeled on the HW2
# service's scripts/disposable_env.sh.
#
# By default it builds the image from product/ at the current commit. With
# IMAGE_REF set to a pushed image pinned by digest, it pulls and checks
# exactly that image instead; the product release workflow does this before
# deploying it.
#
# Checks, with no real credentials and no network calls to any provider:
#   - the image records the commit, runs as non-root, and holds no .env,
#     .git, Terraform or credential files;
#   - bad configuration stops startup, naming the variable and printing no
#     configured value: nothing set; a shared developer credential
#     (TRELLO_TOKEN) or an old *_PROVIDER variable set (#111); no
#     TOKEN_ENCRYPTION_KEYS; STATE_DB_URL unset, not a postgresql:// URL, or
#     naming an unreachable database; no sign-in configuration
#     (PUBLIC_BASE_URL and the Clerk variables);
#   - with the fake connectors (selected through the same *_CONNECTOR
#     variables as the real ones) and a throwaway Postgres container as the
#     state store, /healthz and /readyz answer, /readyz reports the commit,
#     startup created the connection tables, and POST /v1/focus-day and
#     GET /v1/connections refuse a request with no session (401).
#
#   A full focus-day run needs a signed-in user with connected providers,
#   which needs a test session for the smoke user (#109, #119); until then it
#   is covered by the test suite (tests/connections, tests/test_focus_day.py).
#
# Usage: product/scripts/disposable_env.sh       (from a clean checkout)
#        IMAGE_REF=<repo>@sha256:<digest> EXPECTED_COMMIT=<sha> product/scripts/disposable_env.sh
# Needs: docker, curl, git, jq.

set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

if [[ -n "${IMAGE_REF:-}" ]]; then
  if [[ ! "$IMAGE_REF" =~ @sha256:[0-9a-f]{64}$ ]]; then
    echo "IMAGE_REF must be pinned by digest (<repo>@sha256:<64 hex>), got '${IMAGE_REF}'." >&2
    exit 2
  fi
  COMMIT="${EXPECTED_COMMIT:-$(git rev-parse HEAD)}"
  IMAGE="$IMAGE_REF"
else
  COMMIT="$(git rev-parse HEAD)"
  IMAGE="ospsd-team4-product-disposable:${COMMIT:0:12}"
fi
CONTAINER="ospsd-team4-product-disposable-$$"
DB_CONTAINER="ospsd-team4-product-disposable-db-$$"
NETWORK="ospsd-team4-product-disposable-net-$$"
PORT="${DISPOSABLE_PORT:-18100}"
# Same major version as docker-compose.yml and CI.
# Amazon's mirror of the official image, so releases do not need Docker Hub.
POSTGRES_IMAGE="public.ecr.aws/docker/library/postgres:17-alpine"

# Fake values. The checks below prove none of them is ever printed.
FAKE_TRELLO_KEY="fake-disposable-trello-key-0000"
FAKE_DROPBOX_KEY="fake-disposable-dropbox-key-0000"
FAKE_DB_PASSWORD="fake-disposable-db-password-0000"
FAKE_CLERK_SECRET="fake-disposable-clerk-secret-0000"
# A throwaway token encryption key: nothing it encrypts outlives the run.
FAKE_TOKEN_KEY="1:ZmFrZS1kaXNwb3NhYmxlLXRva2VuLWtleS0wMDAwMDA="
FAKE_CLERK_SECRET_KEY="fake-disposable-clerk-secret-key-0000"

# Sign-in configuration (startup requires it). Clerk is never contacted.
SIGN_IN=(
  -e PUBLIC_BASE_URL=http://127.0.0.1:8000
  -e CLERK_ISSUER=https://fake-disposable.clerk.accounts.dev
  -e CLERK_CLIENT_ID=fake-disposable-clerk-client
  -e CLERK_CLIENT_SECRET="$FAKE_CLERK_SECRET"
  -e CLERK_SECRET_KEY="$FAKE_CLERK_SECRET_KEY"
)
FAKE_CONNECTORS=(
  -e TRELLO_CONNECTOR=ospsd_team4_product.fakes.connectors:FakeTrelloConnector
  -e GOOGLE_CALENDAR_CONNECTOR=ospsd_team4_product.fakes.connectors:FakeGoogleCalendarConnector
  -e DROPBOX_CONNECTOR=ospsd_team4_product.fakes.connectors:FakeDropboxConnector
)
FAKES=("${FAKE_CONNECTORS[@]}" -e TOKEN_ENCRYPTION_KEYS="$FAKE_TOKEN_KEY" "${SIGN_IN[@]}")
STATE_DB_URL="postgresql://focus_day:${FAKE_DB_PASSWORD}@${DB_CONTAINER}:5432/focus_day"

failures=0
pass() { printf '  PASS  %s\n' "$1"; }
fail() {
  printf '  FAIL  %s\n' "$1"
  failures=$((failures + 1))
}

cleanup() {
  docker rm -f "$CONTAINER" "$DB_CONTAINER" >/dev/null 2>&1 || true
  docker network rm "$NETWORK" >/dev/null 2>&1 || true
  if [[ "${KEEP_IMAGE:-0}" != "1" ]]; then
    docker rmi -f "$IMAGE" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

if [[ -n "${IMAGE_REF:-}" ]]; then
  echo "Pulling ${IMAGE}"
  docker pull --quiet "$IMAGE" >/dev/null
else
  if [[ -n "$(git status --porcelain --untracked-files=no -- product)" ]]; then
    echo "note: tracked files in product/ have uncommitted changes; the image"
    echo "      includes them, so it is not exactly commit ${COMMIT}."
  fi
  echo "Building ${IMAGE} from ${COMMIT}"
  docker build --quiet --build-arg GIT_SHA="$COMMIT" -t "$IMAGE" product >/dev/null
fi

echo "Checking the image"
label="$(docker inspect --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}' "$IMAGE")"
[[ "$label" == "$COMMIT" ]] && pass "image label records commit" || fail "image label is '${label}'"

uid="$(docker run --rm --entrypoint id "$IMAGE" -u)"
[[ "$uid" != "0" ]] && pass "runs as non-root (uid ${uid})" || fail "runs as root"

leaked="$(docker run --rm --entrypoint sh "$IMAGE" -c \
  'find /app -xdev \( -name ".env" -o -name ".env.*" -o -name ".git" -o -name "*.tfstate*" -o -name "*.tfvars" -o -name "token*.json" -o -name ".dropbox_token*.json" -o -name "client_secret*.json" \) 2>/dev/null; true')"
[[ -z "$leaked" ]] && pass "no .env, .git, Terraform or credential files in /app" || fail "found: ${leaked}"

# Runs the image with the given arguments; it must exit non-zero, name
# `expected` and print none of the fake values.
expect_startup_failure() {
  local description="$1" expected="$2"
  shift 2
  local output status
  output="$(docker run --rm -e PORT=8000 "$@" "$IMAGE" 2>&1)" && status=0 || status=$?
  [[ "$status" -ne 0 ]] && pass "${description}: exits non-zero (${status})" \
    || fail "${description}: started"
  grep -q "$expected" <<<"$output" && pass "${description}: names ${expected}" \
    || fail "${description}: does not name ${expected}"
  grep -qe "$FAKE_TRELLO_KEY" -e "$FAKE_DROPBOX_KEY" -e "ZmFrZS1kaXNwb3NhYmxl" \
    -e "$FAKE_DB_PASSWORD" -e "$FAKE_CLERK_SECRET" -e "$FAKE_CLERK_SECRET_KEY" <<<"$output" \
    && fail "${description}: printed a configured value" \
    || pass "${description}: prints no configured value"
}

echo "Starting with bad configuration"
expect_startup_failure "nothing configured" "TRELLO_CONNECTOR" \
  -e TRELLO_API_KEY="$FAKE_TRELLO_KEY" -e STATE_DB_URL=memory:// "${SIGN_IN[@]}"
expect_startup_failure "a shared developer credential" "TRELLO_TOKEN is set" \
  "${FAKES[@]}" -e STATE_DB_URL=memory:// -e TRELLO_TOKEN="$FAKE_TRELLO_KEY"
expect_startup_failure "an old provider variable" "TRACKER_PROVIDER is no longer used" \
  "${FAKES[@]}" -e STATE_DB_URL=memory:// \
  -e TRACKER_PROVIDER=ospsd_team4_product.fakes:InMemoryIssueProvider
expect_startup_failure "no token encryption key" "Missing required configuration: TOKEN_ENCRYPTION_KEYS" \
  "${FAKE_CONNECTORS[@]}" "${SIGN_IN[@]}" -e STATE_DB_URL=memory://
expect_startup_failure "no state database" "Missing required configuration: STATE_DB_URL" \
  "${FAKES[@]}"
expect_startup_failure "state database not Postgres" "STATE_DB_URL must be a postgresql:// URL" \
  "${FAKES[@]}" -e STATE_DB_URL="mysql://focus_day:${FAKE_DB_PASSWORD}@db/focus_day"
expect_startup_failure "state database unreachable" "Cannot connect to state database" \
  "${FAKES[@]}" -e STATE_DB_URL="postgresql://focus_day:${FAKE_DB_PASSWORD}@127.0.0.1:1/focus_day"
expect_startup_failure "no sign-in configuration" "Missing required configuration: PUBLIC_BASE_URL" \
  "${FAKE_CONNECTORS[@]}" -e TOKEN_ENCRYPTION_KEYS="$FAKE_TOKEN_KEY" -e STATE_DB_URL=memory://

echo "Starting a throwaway state database"
docker network create "$NETWORK" >/dev/null
docker run -d --name "$DB_CONTAINER" --network "$NETWORK" \
  -e POSTGRES_USER=focus_day -e POSTGRES_PASSWORD="$FAKE_DB_PASSWORD" -e POSTGRES_DB=focus_day \
  "$POSTGRES_IMAGE" >/dev/null
for _ in $(seq 1 60); do
  docker exec "$DB_CONTAINER" pg_isready -q -U focus_day -d focus_day -h 127.0.0.1 && break
  sleep 1
done

echo "Starting with the fake connectors on port ${PORT}"
docker run -d --name "$CONTAINER" --network "$NETWORK" -p "127.0.0.1:${PORT}:8000" -e PORT=8000 \
  "${FAKES[@]}" -e STATE_DB_URL="$STATE_DB_URL" -e TRELLO_API_KEY="$FAKE_TRELLO_KEY" "$IMAGE" >/dev/null

for _ in $(seq 1 60); do
  curl -fsS "http://127.0.0.1:${PORT}/healthz" >/dev/null 2>&1 && break
  sleep 1
done

health="$(curl -sS -w ' %{http_code}' "http://127.0.0.1:${PORT}/healthz" || true)"
[[ "$health" == *' 200' ]] && pass "/healthz 200" || fail "/healthz: ${health}"

ready="$(curl -sS -w ' %{http_code}' "http://127.0.0.1:${PORT}/readyz" || true)"
echo "  /readyz -> ${ready}"
[[ "$ready" == *' 200' ]] && pass "/readyz 200" || fail "/readyz not 200"
[[ "$ready" == *"\"commit\":\"${COMMIT}\""* ]] && pass "/readyz reports commit" || fail "/readyz commit mismatch"

for route in "POST /v1/focus-day" "GET /v1/connections"; do
  status="$(curl -sS -o /dev/null -w '%{http_code}' -X "${route% *}" \
    "http://127.0.0.1:${PORT}${route#* }" -H 'content-type: application/json' \
    -d '{"day": "2026-11-18"}' || true)"
  [[ "$status" == "401" ]] && pass "${route} without a session: 401" \
    || fail "${route} without a session: ${status}"
done

tables="$(docker exec "$DB_CONTAINER" psql -U focus_day -d focus_day -tAc \
  "SELECT count(*) FROM information_schema.tables WHERE table_name IN ('provider_connections', 'connect_requests')" 2>&1 || true)"
[[ "$tables" == "2" ]] && pass "startup created the connection tables" \
  || fail "connection tables: '${tables}'"

logs="$(docker logs "$CONTAINER" 2>&1)"
grep -qe "$FAKE_TRELLO_KEY" -e "$FAKE_DB_PASSWORD" -e "$FAKE_CLERK_SECRET" -e "$FAKE_CLERK_SECRET_KEY" <<<"$logs" \
  && fail "logs contain a credential" || pass "logs contain no credential"

echo
if [[ "$failures" -eq 0 ]]; then
  echo "All product disposable-environment checks passed for ${IMAGE}; removing the container and image."
else
  echo "${failures} check(s) failed for ${IMAGE}; removing the container and image."
  exit 1
fi
