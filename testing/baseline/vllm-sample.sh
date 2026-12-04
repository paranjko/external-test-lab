#!/usr/bin/env bash
# Samples the vLLM queue, KV cache use and generated tokens of each ML host every few seconds while a load step runs.
# Read only: the host prints, nothing is written there. Lines go to <out>/vllm-<host>.tsv on the machine running this.
# Usage: vllm-sample.sh <out dir> <seconds> <ssh host>...   Stops after <seconds>.
set -uo pipefail
out=${1:?out dir} dur=${2:?seconds}; shift 2
[ $# -gt 0 ] || { echo "give ssh hosts" >&2; exit 2; }
mkdir -p "$out"
interval=${INTERVAL:-5}
for h in "$@"; do
  # shellcheck disable=SC2029
  timeout "$dur" ssh -o BatchMode=yes "$h" "p=\$(docker port \$(docker ps --format '{{.Names}}' | grep -m1 inference) 5000 | head -n1 | sed 's/.*://')
    while :; do curl -s -m 3 localhost:\$p/metrics | awk -v t=\$(date -u +%s) '/^vllm:(num_requests_running|num_requests_waiting|kv_cache_usage_perc|generation_tokens_total|prompt_tokens_total)\\{/ { sub(/\\{.*\\}/, \"\", \$1); printf \"%s\\t%s\\t%s\\n\", t, \$1, \$2 }'; sleep $interval; done" \
    > "$out/vllm-$h.tsv" 2>"$out/vllm-$h.err" &
done
wait
