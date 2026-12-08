#!/usr/bin/env bash
# Runs as root for each request from the runner's hooks: "load" while a job runs, "drop" after it.
set -uo pipefail
export SSH_AUTH_SOCK=/run/drift-agent/sock
answer() { logger -t drift-key -- "$cmd: $1"; echo "$1"; }

# A process name can be set by anyone; the parent chain from the socket's peer to the runner service cannot.
from_job() {
  local pid main exe ppid
  pid=$(/usr/bin/python3 -I -c 'import socket, struct; s = socket.socket(fileno=0)
print(struct.unpack("3i", s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]); s.detach()') || return 1
  main=$(systemctl show -p MainPID --value gha-runner.service)
  [[ $main =~ ^[1-9][0-9]*$ ]] || return 1
  while [[ $pid =~ ^[0-9]+$ ]] && (( pid > 1 )); do
    exe=$(readlink "/proc/$pid/exe" 2>/dev/null) || return 1
    ppid=$(ps -o ppid= -p "$pid" | tr -d ' ')
    [[ $exe == /opt/gha-runner/bin/Runner.Worker && $ppid == "$main" ]] && return 0
    pid=$ppid
  done
  return 1
}

cmd=""
read -r -t 5 cmd || true
case "$cmd" in
  load)
    if ! from_job; then answer "refused: not from the running job"; exit 1; fi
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
