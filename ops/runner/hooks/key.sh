#!/usr/bin/env bash
# Runs as root for each request from the runner's hooks: "load" while a job runs, "drop" after it.
set -uo pipefail
export SSH_AUTH_SOCK=/run/drift-agent/sock
answer() { logger -t drift-key -- "$cmd: $1"; echo "$1"; }
cmd=""
read -r -t 5 cmd || true
case "$cmd" in
  load)
    if ! pgrep -u gha-runner -x Runner.Worker >/dev/null; then answer "refused: no job"; exit 1; fi
    if ! sha256sum --quiet -c /etc/drift/baseline.sha256 >/dev/null 2>&1; then answer "refused: installed files differ from the baseline"; exit 1; fi
    # 75 minutes: the job timeout and a margin, in case the completed hook never runs
    if ssh-add -q -t 4500 /etc/drift/key/drift_ed25519; then answer ok; else answer "failed: ssh-add"; exit 1; fi
    ;;
  drop)
    ssh-add -q -D 2>/dev/null || true
    answer ok
    ;;
  *) answer "refused: unknown request"; exit 1 ;;
esac
