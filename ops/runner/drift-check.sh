#!/usr/bin/env bash
# Run the playbooks in check mode on the drift runner; the full output with diffs stays on the runner.
set -euo pipefail
repo="$(git rev-parse --show-toplevel)"
out="/var/lib/drift/$(date -u +%Y%m%dT%H%M%SZ)-${GITHUB_RUN_ID:-manual}"
install -d -m 0700 "$out"
export DRIFT_SUMMARY="$out/summary.jsonl"
export ANSIBLE_CALLBACK_PLUGINS="$repo/ops/runner" ANSIBLE_CALLBACKS_ENABLED=drift_summary
export ANSIBLE_SSH_ARGS="-F /etc/drift/ssh_config -o ControlMaster=auto -o ControlPersist=60s"
export SSH_AUTH_SOCK="${SSH_AUTH_SOCK:-/run/drift-agent/sock}"
: >"$DRIFT_SUMMARY"
playbooks=(host-prep.yml harden.yml monitoring-targets.yml nginx.yml edge.yml)
cd "$repo/ops/ansible"
for pb in "${playbooks[@]}"; do
  rc=0
  /opt/drift/venv/bin/ansible-playbook "$pb" --limit 'all:!detached' --check --diff >"$out/${pb%.yml}.log" 2>&1 || rc=$?
  # 2 and 4: failed or unreachable hosts, already in the summary
  case "$rc" in 0|2|4) ;; *) echo "$pb did not run (exit $rc)" >&2; exit 1 ;; esac
done
find /var/lib/drift -mindepth 1 -maxdepth 1 -mtime +30 -exec rm -rf {} +
/opt/drift/venv/bin/python "$repo/ops/runner/report.py" "$DRIFT_SUMMARY" "${playbooks[@]}"
