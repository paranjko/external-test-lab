#!/usr/bin/env bash
# open: check the installed files, restart the runner clean, load the key for 90 minutes.
# close: drop the key and restart the runner clean.
set -euo pipefail
export SSH_AUTH_SOCK=/run/drift-agent/sock
case "${1:-}" in
  open)
    if ! sha256sum --quiet -c /etc/drift/baseline.sha256 >/dev/null 2>&1; then
      logger -t drift-window -- "installed files differ from the baseline, window stays closed"
      exit 1
    fi
    systemctl restart gha-runner.service
    ssh-add -q -t 5400 /etc/drift/key/drift_ed25519
    logger -t drift-window -- "open"
    ;;
  close)
    ssh-add -q -D || true
    systemctl restart gha-runner.service
    logger -t drift-window -- "closed"
    ;;
  *) echo "usage: $0 open|close" >&2; exit 2 ;;
esac
