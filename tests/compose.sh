#!/bin/sh
# Starts deploy/compose, kills the primary while a client publishes, and looks at the metrics, the
# alerts and the dashboard. Usage: tests/compose.sh IMAGE
set -eu
cd "$(dirname "$0")/.."
export BLOODSTREAM_IMAGE="$1" PYTHONPATH=clients/python
servers=127.0.0.1:7433,127.0.0.1:7443,127.0.0.1:7453
compose="docker compose -f deploy/compose/compose.yaml"
trap '$compose logs --tail 30 a b c; $compose down --volumes' EXIT
$compose up --detach --wait

ask() { curl -fsS --get http://127.0.0.1:9090/api/v1/query --data-urlencode "query=$1" | python3 -c 'import json, sys; r = json.load(sys.stdin)["data"]["result"]; print(r[0]["metric"].get("instance", r[0]["value"][1]) if r else "")'; }
wait_for() { for _ in $(seq 60); do [ "$(ask "$1")" = "$2" ] && return; sleep 1; done; echo "never true: $1 is $2" >&2; exit 1; }

wait_for 'sum(bloodstream_cluster_joined)' 3
python3 tests/witness.py 20 "$servers" &
witness=$!
sleep 5
primary=$(ask 'bloodstream_cluster_primary == 1')
echo "killing the primary, $primary"
$compose kill "${primary%%:*}"
sleep 6
$compose start "${primary%%:*}"
wait "$witness"
wait_for 'sum(bloodstream_cluster_joined)' 3
wait_for 'sum(up)' 3

# The backup service makes a copy every night, and here one more. Then everything else is lost.
python3 tests/witness.py 3 "$servers" kept
$compose run --rm backup backup /data --keep 7 --server a:7433,b:7433,c:7433
$compose down
docker volume rm bloodstream_data-a bloodstream_data-b bloodstream_data-c
$compose run --rm restore
$compose up --detach --wait
found=$(python3 tests/witness.py 3 "$servers" kept)
echo "$found"
echo "$found" | grep -q "^[1-9][0-9]* messages were there"
wait_for 'sum(bloodstream_cluster_joined)' 3
wait_for 'sum(up)' 3

# The alerts are loaded and silent, and Grafana knows the dashboard.
rules() { curl -fsS http://127.0.0.1:9090/api/v1/rules | python3 -c 'import json, sys; print(sum(r["health"] == "ok" for g in json.load(sys.stdin)["data"]["groups"] for r in g["rules"]))'; }
for _ in $(seq 60); do [ "$(rules)" -ge 11 ] && break; sleep 1; done
[ "$(rules)" -ge 11 ]
[ "$(ask 'count(ALERTS{alertstate="firing"}) or vector(0)')" = 0 ]
for _ in $(seq 60); do curl -fsS http://127.0.0.1:3000/api/dashboards/uid/bloodstream > /dev/null 2>&1 && break; sleep 1; done
curl -fsS http://127.0.0.1:3000/api/dashboards/uid/bloodstream > /dev/null
echo ok
