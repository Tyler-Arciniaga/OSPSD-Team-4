
## 10.6 Detection and recovery

### Runbook: service down

**Target:** the disposable product service. Find its `SERVICE_URL` in the
`product-disposable` GitHub environment. Confirm the service name in Render
before starting the drill.

1. In Grafana Cloud Synthetic Monitoring, create an HTTP check for the
   disposable service's `/readyz` endpoint. Expect HTTP 200. Record the probe,
   interval, timeout, and how long the check must fail before alerting.
2. Route the alert to a contact point the responder can receive. Enable
   resolved notifications. Include this runbook's URL in the alert:
   `https://github.com/Tyler-Arciniaga/OSPSD-Team-4/blob/main/product/docs/LAUNCH.md#runbook-service-down`.
   While this change is under review, use the branch link.
3. Confirm the check is passing. Record the current UTC time, deployed commit,
   and service name. Announce the start of the disposable-service drill.
4. Suspend the **disposable** service in Render. Record when you suspended it,
   when Grafana reported the failure, and when the responder actually received
   the notification. A red dashboard alone does not establish delivery.
5. Resume the same service. For this suspension drill, resuming it is the
   recovery action. If readiness still fails, inspect the service events and
   startup logs. For a release regression, use the rollback procedure in
   [DEPLOYMENT.md](DEPLOYMENT.md) with the disposable target.
6. Verify `/readyz` returns 200 and reports the expected commit. Confirm the
   synthetic check passes again and the resolved notification arrives. Record
   both times. Report the recovery in the same channel used to announce the drill.

### Runbook: back up and restore product state

**Prerequisites:** authorized access to the production state database's
External URL, a compatible `pg_dump` client, Docker Compose, and `uv`.
Use an approved machine for handling production data. Record the database's
creation and expiry dates from Render. Choose a time when an approved plan
with at least one block exists so the restored application has something to read.

Run the block below from `product/` in **zsh**. It prompts privately for the
source URL, creates a custom-format dump outside the repository, and restores
it into a fresh local Compose database container on a random loopback port.
The container and temporary dump are removed when the block exits. The source
database is used only by `pg_dump`.

```sh
(
  set -eu
  set -o pipefail
  umask 077
  command -v pg_dump >/dev/null
  docker compose config --services | grep -qx db

  drill_dir=$(mktemp -d)
  drill_container=""
  cleanup() {
    if [[ -n "$drill_container" ]]; then
      docker rm -fv "$drill_container" >/dev/null || echo "Remove drill container: $drill_container"
    fi
    rm -f "$drill_dir/state.dump"
    rmdir "$drill_dir"
  }
  trap cleanup EXIT

  read -rs 'source_url?Paste the production Postgres External URL, then press Enter: '
  echo
  [[ -n "$source_url" ]]
  date -u '+Backup started %Y-%m-%dT%H:%M:%SZ'
  PGDATABASE="$source_url" PGSSLMODE=require pg_dump \
    --format=custom --no-owner --no-privileges --file="$drill_dir/state.dump"
  unset source_url
  date -u '+Backup finished %Y-%m-%dT%H:%M:%SZ'

  date -u '+Recovery started %Y-%m-%dT%H:%M:%SZ'
  drill_container=$(docker compose run -d --no-deps -p '127.0.0.1::5432' db)
  for attempt in {1..60}; do
    docker exec "$drill_container" pg_isready -h 127.0.0.1 -U focus_day -d focus_day >/dev/null && break
    sleep 1
  done
  docker exec "$drill_container" pg_isready -h 127.0.0.1 -U focus_day -d focus_day
  docker exec -i "$drill_container" pg_restore \
    --username=focus_day --dbname=focus_day --no-owner --no-privileges \
    --single-transaction --exit-on-error < "$drill_dir/state.dump"

  drill_port=$(docker port "$drill_container" 5432/tcp | awk -F: '/^127\.0\.0\.1:/ {print $NF}')
  [[ -n "$drill_port" ]]
  DRILL_URL="postgresql://focus_day:focus_day@127.0.0.1:$drill_port/focus_day" \
    uv run --locked python - <<'PY'
import os

import psycopg
from ospsd_team4_product.store import PostgresStateStore

url = os.environ["DRILL_URL"]
with psycopg.connect(url) as conn:
    row = conn.execute(
        "SELECT user_id, day, count(*) FROM plan_blocks "
        "GROUP BY user_id, day ORDER BY day DESC, user_id LIMIT 1"
    ).fetchone()
if row is None:
    raise SystemExit("No saved plan blocks in the backup. Record this and repeat with a known plan.")

user_id, day, expected_count = row
store = PostgresStateStore.connect(url)
try:
    plan = store.get_plan(user_id, day)
    if plan is None or len(plan) != expected_count:
        raise SystemExit("The application could not read the expected restored plan.")
    print(f"Restored plan read through the product store: {len(plan)} block(s).")
finally:
    store.close()
PY
  date -u '+Recovery verified %Y-%m-%dT%H:%M:%SZ'
)
```

Record the verified recovery duration from **Recovery started** through
**Recovery verified**. The dump captures a database snapshot. Changes committed
after that snapshot can be lost. For the drill, use the backup start time as a
conservative reference and report the gap to the simulated incident.
Record only elapsed times, counts, and errors with sensitive details removed.

### Rehearsal evidence

| Observation | Result |
| --- | --- |
| Disposable service, release commit, probe settings | Pending |
| Service suspended / alert fired / notification received (UTC) | Pending |
| Service resumed / readiness returned / resolved notification received (UTC) | Pending |
| Production database creation and expiry dates | Pending |
| Backup start and finish / restore start and verification (UTC) | Pending |
| Restored plan read, recovery duration, potential data-loss window | Pending |
| Independent operator, unclear instructions, fixes and retest | Pending |
