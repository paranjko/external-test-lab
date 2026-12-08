#!/usr/bin/env bash
# Runs as root before the runner starts: nothing a job left behind survives a restart.
set -euo pipefail
SSH_AUTH_SOCK=/run/drift-agent/sock ssh-add -q -D 2>/dev/null || true
for pid in $(pgrep -u gha-runner || true); do
  grep -q '/drift-agent\.service$' "/proc/$pid/cgroup" 2>/dev/null || kill -KILL "$pid" 2>/dev/null || true
done
for d in /opt/gha-runner/_work /home/gha-runner; do
  find "$d" -mindepth 1 -delete
done
find /var/tmp /dev/shm -xdev -user gha-runner -delete 2>/dev/null || true
