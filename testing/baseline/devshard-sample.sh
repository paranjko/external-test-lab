#!/usr/bin/env bash
# Samples the metrics of each devshardd process on each devshard host, so every DevShard version is measured on its own.
# The public /devshard/metrics of a host shows only the newest version; each process is read inside the versiond network.
# Read only: the host prints, nothing is written there. Each sample is one gzip member of <out>/devshard-<host>.tsv.gz,
# so the file stays readable if this is killed. Line: <unix time> <version> <metric line>, tab separated.
# Usage: devshard-sample.sh <out dir> <seconds> <ssh host>...   Stops after <seconds> or when <out dir>/DONE appears.
set -uo pipefail
out=${1:?out dir} dur=${2:?seconds}; shift 2
[ $# -gt 0 ] || { echo "give ssh hosts" >&2; exit 2; }
mkdir -p "$out"
interval=${INTERVAL:-15}

# shellcheck disable=SC2016
probe='t=$(date -u +%s)
c=$(docker ps --format "{{.Names}}" | grep -m1 -E "(^|-)versiond(-[0-9]+)?$") || exit 0
pid=$(docker inspect -f "{{.State.Pid}}" "$c") || exit 0
docker top "$c" -o pid,args | sed -nE "s#.*/opt/versiond/bin/([^/]+)/([0-9a-f]+)/devshardd .*--port ([0-9]+).*#\1 \2 \3#p" |
while read -r v sha port; do
  printf "%s\t%s\tbinary %s port %s\n" "$t" "$v" "$sha" "$port"
  nsenter -t "$pid" -n curl -s -m 5 "localhost:$port/metrics" |
    grep -E "^(devshardd_|devshard_(request_terminal|interruption|mlnode|validation|mempool|memory|inference_timeouts)|process_(resident_memory|cpu_seconds|start_time)|go_goroutines)" |
    sed "s/^/$t\t$v\t/"
done'

end=$(( $(date +%s) + dur ))
while [ ! -e "$out/DONE" ] && [ "$(date +%s)" -lt "$end" ]; do
  start=$(date +%s)
  for h in "$@"; do
    { printf '%s\n' "$probe" | timeout 30 ssh -o BatchMode=yes -o ConnectTimeout=8 "$h" bash -s 2>>"$out/devshard-$h.err" |
        gzip -c >> "$out/devshard-$h.tsv.gz"; } &
  done
  wait
  sleep $(( interval - ($(date +%s) - start) > 0 ? interval - ($(date +%s) - start) : 0 ))
done
