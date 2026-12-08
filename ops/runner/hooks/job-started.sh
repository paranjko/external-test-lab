#!/usr/bin/env bash
# Refuse every job on the drift runner except the drift check from main, before its first step;
# for that job, ask root for the key.
set -u
repo=paranjko/external-test-lab
reason=""
[[ "${GITHUB_REPOSITORY:-}" == "$repo" ]] || reason=repository
[[ "${GITHUB_REF:-}" == refs/heads/main ]] || reason=ref
[[ "${GITHUB_EVENT_NAME:-}" == schedule || "${GITHUB_EVENT_NAME:-}" == workflow_dispatch ]] || reason=event
[[ "${GITHUB_WORKFLOW_REF:-}" == "$repo/.github/workflows/drift-check.yml@refs/heads/main" ]] || reason=workflow
[[ "${GITHUB_JOB:-}" == drift ]] || reason=job
logger -t drift-hook -- "${reason:-allow} run=${GITHUB_RUN_ID:-} event=${GITHUB_EVENT_NAME:-} ref=${GITHUB_REF:-} workflow=${GITHUB_WORKFLOW_REF:-} sha=${GITHUB_SHA:-}"
if [[ -n "$reason" ]]; then
  echo "drift runner refused this job: $reason" >&2
  exit 1
fi
/etc/drift/hooks/ask-key.sh load || { echo "drift runner: the key was not loaded" >&2; exit 1; }
