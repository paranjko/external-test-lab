#!/usr/bin/env bash
# Read only: a dump of each gateway's accounting.db once per epoch, plus a health line every poll.
set -uo pipefail

usage() {
  echo "usage: $0 OUT_DIR UNTIL_UTC HOST:CONTAINER:DB [HOST:CONTAINER:DB ...]" >&2
  echo "  example: $0 ./ledger 2026-12-11T12:00:00Z gdc-node0:gateway-v6:/srv/gateway-v6/state/accounting.db" >&2
  exit 2
}
[ $# -ge 3 ] || usage
OUT=$1 UNTIL=$2; shift 2
TARGETS=("$@")
STATS_PORT=${STATS_PORT:-19146}
METRICS_PORT=${METRICS_PORT:-18146}
POLL=${POLL:-900}
SETTLE=${SETTLE:-2700}
EVERY=${EVERY:-0}
FROM=${FROM:-}
CHAIN_API=${CHAIN_API:-}
EA=${EA:-$(dirname "$0")/../economic-auditor/ea.py}

END=$(python3 -c 'import sys,datetime;print(int(datetime.datetime.fromisoformat(sys.argv[1].replace("Z","+00:00")).timestamp()))' "$UNTIL") || usage
mkdir -p "$OUT"
SSH=(ssh -n -o ConnectTimeout=10 -o BatchMode=yes)

log() { echo "$(date -u +%FT%TZ) $*"; }
host_of() { echo "${1%%:*}"; }

current_epoch() {
  "${SSH[@]}" "$(host_of "${TARGETS[0]}")" "curl -s -m 10 127.0.0.1:$STATS_PORT/api/v1/epochs/current/participants" 2>/dev/null \
    | python3 -c 'import sys,json;print(json.load(sys.stdin)["epoch_index"])' 2>/dev/null
}

health() {
  local t host container out
  for t in "${TARGETS[@]}"; do
    IFS=: read -r host container _ <<<"$t"
    out=$("${SSH[@]}" "$host" "docker inspect -f '{{.RestartCount}} {{.State.StartedAt}} {{.State.Status}} {{.Config.Image}} {{.Image}}' $container; docker stats --no-stream --format '{{.MemUsage}}' $container; curl -s -m 10 127.0.0.1:$METRICS_PORT/metrics | grep -E '^devshard_gateway_limit_rejections_total|^process_resident_memory_bytes'" 2>/dev/null)
    log "health $host $(printf '%s\n' "$out" | python3 -c '
import sys
L = sys.stdin.read().splitlines()
F = L[0].split() if L else []
rej = [l.split("{", 1)[1].replace("\"", "").replace("}", "") for l in L if l.startswith("devshard_gateway_limit_rejections_total")]
rss = [l.split()[-1] for l in L if l.startswith("process_resident_memory_bytes")]
print("restarts/started/status=" + (" ".join(F[:3]) or "?"),
      "| mem", L[1] if len(L) > 1 else "?",
      "| rss", "%.0fMiB" % (float(rss[0]) / 2**20) if rss else "?",
      "| rejections", "; ".join(rej) or "none",
      "| image", " ".join(F[3:5]) or "?")')"
  done
}

snapshot() {
  local epoch=$1 ts t host db x failed=()
  ts=$(date -u +%m%d-%H%M)
  for t in "${TARGETS[@]}"; do
    IFS=: read -r host _ db <<<"$t"
    # One read transaction, so every table comes from the same database state.
    "${SSH[@]}" "$host" "python3 -c 'import sqlite3,sys
c = sqlite3.connect(\"file:$db?mode=ro\", uri=True)
c.execute(\"BEGIN\")
for line in c.iterdump():
    sys.stdout.write(line + \"\\n\")'" 2>/dev/null | gzip >"$OUT/$host-accounting-e$epoch-$ts.sql.gz" || failed+=("$host:accounting")
    for x in $((epoch - 2)) $((epoch - 1)); do
      "${SSH[@]}" "$host" "curl -sf -m 30 127.0.0.1:$STATS_PORT/api/v1/epochs/$x/events" >"$OUT/$host-events-e$x-$ts.json" 2>/dev/null || failed+=("$host:events-e$x")
      "${SSH[@]}" "$host" "curl -sf -m 30 127.0.0.1:$STATS_PORT/api/v1/epochs/$x/participants" >"$OUT/$host-participants-e$x-$ts.json" 2>/dev/null || failed+=("$host:participants-e$x")
    done
  done
  local files=("$OUT"/*-"$ts"*)
  if [ ${#failed[@]} -gt 0 ]; then
    log "FAIL snapshot epoch $epoch, retry at next poll: ${failed[*]}"
    return 1
  fi
  log "snapshot epoch $epoch: ${#files[@]} files, $(du -ch "${files[@]}" | tail -1 | cut -f1)"
}

settlements() {
  [ -n "$CHAIN_API" ] || return 0
  log "settlements $(python3 "$EA" fetch "$OUT" --api "$CHAIN_API" 2>&1 | tail -1)"
}

seen=$(current_epoch)
[ -n "$seen" ] || { log "no epoch from $(host_of "${TARGETS[0]}"):$STATS_PORT"; exit 1; }
if [ -n "$FROM" ]; then
  start=$(python3 -c 'import sys,datetime;print(int(datetime.datetime.fromisoformat(sys.argv[1].replace("Z","+00:00")).timestamp()))' "$FROM") || usage
  log "waiting for $FROM"
  while [ "$(date +%s)" -lt "$start" ]; do sleep 30; done
  seen=$(current_epoch)
fi
log "start, epoch $seen, until $UNTIL"
last="" changed=0
snapshot "$seen" && last=$seen && settlements
health
while [ "$(date +%s)" -lt "$END" ] && [ ! -f "$OUT/STOP" ]; do
  sleep "$POLL"
  health
  e=$(current_epoch) || continue
  [ -n "$e" ] || continue
  if [ "$e" != "$seen" ]; then
    [ $((e - seen)) -gt 1 ] && log "WARN epochs $((seen + 1))..$((e - 1)) passed between polls"
    seen=$e changed=$(date +%s)
    log "epoch $e seen"
  fi
  if [ "$EVERY" = 1 ] || { [ "$seen" != "$last" ] && [ $(($(date +%s) - changed)) -ge "$SETTLE" ]; }; then
    snapshot "$seen" && last=$seen && settlements
  fi
done
settlements
log "stop"
