#!/bin/bash
# Checks the model of the cluster with TLC, which needs Java 11 or later. Then it takes rules out of
# the model one at a time, and TLC has to find what goes wrong. Set TLC to the path of
# tla2tools.jar, or it is fetched and compared with its checksum.
set -eu
cd "$(dirname "$0")/.."
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
if [ -z "${TLC:-}" ]; then
  TLC=$work/tla2tools.jar
  curl -sSfL --retry 3 -o "$TLC" https://github.com/tlaplus/tlaplus/releases/download/v1.7.4/tla2tools.jar
  echo "936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88  $TLC" | shasum -a 256 -c - >/dev/null
fi
bad=0

check() { # name, streams, terms, writes, lost disks, text to take out of the model or nothing, what goes in its place
  dir="$work/$1"
  mkdir "$dir"
  python3 - "$dir" "${6:-}" "${7:-TRUE}" <<'PY'
import sys
where, text, other = sys.argv[1:]
model = open("model/Cluster.tla").read()
if text and model.count(text) != 1:
    sys.exit(f"expected the text once: {text}")
open(f"{where}/Cluster.tla", "w").write(model.replace(text, other) if text else model)
PY
  sed "s/Streams = {x}/Streams = {$2}/; s/MaxTerm = 3/MaxTerm = $3/; s/MaxWrites = 1/MaxWrites = $4/; s/MaxLosses = 0/MaxLosses = $5/" model/Cluster.cfg >"$dir/Cluster.cfg"
  (cd "$dir" && java -XX:+UseParallelGC -Xmx3g -jar "$TLC" -workers auto -metadir "$dir/states" Cluster >out 2>&1) || true
  found=$(grep -Eo '[0-9]+ distinct states found' "$dir/out" | tail -1)
  if [ -z "${6:-}" ]; then
    if grep -q 'No error has been found' "$dir/out"; then echo "holds    $1: $found"; else echo "BROKEN   $1"; tail -60 "$dir/out"; bad=1; fi
  elif grep -Eq 'is violated|properties were violated' "$dir/out"; then echo "caught   $1"
  else echo "MISSED   $1"; tail -5 "$dir/out"; bad=1; fi
  rm -rf "$dir/states"
}

check one-lost-disk x 3 1 1
check two-streams x,y 2 1 0
check vote-twice x 2 1 0 'term[v] = term[c] /\ voted[v] = Nobody'
check keep-own-log x 3 1 0 '\A w \in Votes(c) : Better(want, ballots[c][w].logs[s])'
check count-lost-disks x 3 1 1 'term[n] = term[p] /\ joined[n]
  /\ IsPrefix(log[n][s], log[p][s])'
check join-without-majority x 3 1 1 'Majority({m \in Nodes : joined[m] /\ m # n /\ term[m] = term[p]})'
check count-before-flush x 3 1 0 'acks[p][s][n] >= k' '(n = p \/ acks[p][s][n] >= k)'
if [ "${1:-}" = long ]; then
  check three-elections x,y 3 1 0
  check old-terms-count x 4 1 0 'log[p][s][k].term = term[p]'
fi
exit $bad
