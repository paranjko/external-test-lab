#!/usr/bin/env bash
# Install the drift-check runner on node15, as root, from a checkout of this repository.
#   ./install.sh setup      user, Ansible, runner, hooks, units, key, SSH config, outbound limits
#   ./install.sh register   register the runner once with a token from Settings > Actions > Runners
#   ./install.sh baseline   record the installed files; the key is loaded only when they match
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(git -C "$here" rev-parse --show-toplevel)"
runner_version=2.338.2
runner_sha256=baebf204307bac6193480852732f0aba2ae97b6c5597c244f4d5558390147c40
R=/opt/gha-runner D=/etc/drift V=/opt/drift/venv
[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }

setup() {
  apt-get install -y -qq python3-venv nftables curl >/dev/null
  id gha-runner >/dev/null 2>&1 || useradd --system --create-home --home-dir /home/gha-runner --shell /bin/bash gha-runner
  passwd -l gha-runner >/dev/null
  for g in sudo docker adm; do gpasswd -d gha-runner "$g" >/dev/null 2>&1 || true; done
  loginctl disable-linger gha-runner 2>/dev/null || true
  echo "DenyUsers gha-runner" >/etc/ssh/sshd_config.d/30-drift.conf
  chmod 0644 /etc/ssh/sshd_config.d/30-drift.conf
  sshd -t && systemctl reload ssh

  ansible=$(grep -oE 'ansible-core==[0-9.]+' "$repo/ops/ansible/Dockerfile" | head -1)
  if ! "$V/bin/pip" show ansible-core 2>/dev/null | grep -qx "Version: ${ansible#*==}"; then
    python3 -m venv --clear "$V" && "$V/bin/pip" install -q "$ansible"
  fi

  if [[ ! -x $R/run.sh ]] || ! grep -qx "$runner_version" "$R/.version" 2>/dev/null; then
    tgz=$(mktemp)
    curl -fsSL -o "$tgz" "https://github.com/actions/runner/releases/download/v$runner_version/actions-runner-linux-x64-$runner_version.tar.gz"
    echo "$runner_sha256  $tgz" | sha256sum -c --quiet -
    install -d -m 0755 "$R" && tar -xzf "$tgz" -C "$R" && rm -f "$tgz"
    "$R/bin/installdependencies.sh" >/dev/null
    echo "$runner_version" >"$R/.version"
  fi
  chown -R root:root "$R" && chmod -R go-w "$R"
  install -d -o gha-runner -g gha-runner -m 0700 "$R/_work" "$R/_diag" /var/lib/drift
  chown -R gha-runner:gha-runner "$R/_work" "$R/_diag"
  [[ ! -f $R/.runner ]] || registration

  # the clock window of the first version
  systemctl disable --now drift-window-open.timer drift-window-close.timer 2>/dev/null || true
  rm -f /etc/systemd/system/drift-window* "$D/hooks/window.sh"

  install -d -m 0755 "$D" "$D/hooks"
  install -m 0755 "$here"/hooks/*.sh "$D/hooks/"
  install -m 0644 "$here"/systemd/* /etc/systemd/system/
  install -d -m 0700 "$D/key"
  [[ -f $D/key/drift_ed25519 ]] || ssh-keygen -q -t ed25519 -N '' -C drift-check@node15 -f "$D/key/drift_ed25519"

  ssh_config
  systemctl daemon-reload
  systemctl enable --now drift-agent.service drift-egress.timer drift-key.socket
  systemctl start drift-egress.service
  echo "public key for the hosts: $(cat "$D/key/drift_ed25519.pub")"
}

# Host gdc-nodeN as in ops/ansible; ports other than 22 come from /etc/drift/ssh_ports ("node13 1099").
ssh_config() {
  "$V/bin/python" - "$repo/ops/ansible/inventory/hosts.yml" "$D/ssh_ports" >"$D/ssh_config.new" <<'EOF'
import sys, yaml
ports = {}
try:
    for line in open(sys.argv[2]):
        if line.split():
            name, port = line.split()
            ports[name] = int(port)
except FileNotFoundError:
    pass
def hosts(group):
    # A second group names a host without its variables.
    yield from ((name, h) for name, h in (group.get("hosts") or {}).items() if h)
    for child in (group.get("children") or {}).values():
        yield from hosts(child)
for name, h in sorted(hosts(yaml.safe_load(open(sys.argv[1]))["all"])):
    print(f"Host gdc-{name}\n  HostName {h['public_host']}\n  Port {ports.get(name, 22)}\n  HostKeyAlias gdc-{name}")
print("Host *\n  User root\n  IdentityAgent /run/drift-agent/sock\n  IdentitiesOnly no\n  BatchMode yes\n"
      "  StrictHostKeyChecking yes\n  UserKnownHostsFile /etc/drift/known_hosts\n  ForwardAgent no\n  ClearAllForwardings yes")
EOF
  mv "$D/ssh_config.new" "$D/ssh_config" && chmod 0644 "$D/ssh_config"
  : >"$D/known_hosts.new"
  missing=()
  while read -r alias host port; do
    key=$(ssh-keyscan -T 5 -t ed25519 -p "$port" "$host" 2>/dev/null || true)
    if [[ -n $key ]]; then awk -v a="$alias" '{ $1 = a; print }' <<<"$key" >>"$D/known_hosts.new"; else missing+=("$alias:$port"); fi
  done < <(awk '$1 == "Host" && $2 != "*" {a=$2} $1 == "HostName" {h=$2} $1 == "Port" {print a, h, $2}' "$D/ssh_config")
  mv "$D/known_hosts.new" "$D/known_hosts" && chmod 0644 "$D/known_hosts"
  if [[ -s $D/known_hosts ]]; then
    echo "host keys, compare with your own known_hosts:"
    ssh-keygen -l -f "$D/known_hosts"
  fi
  if (( ${#missing[@]} )); then
    echo "no host key from ${missing[*]}: put their SSH ports in $D/ssh_ports and run setup again" >&2
    return 1
  fi
}

register() {
  read -rsp "registration token: " token && echo
  chown gha-runner "$R"
  sudo -u gha-runner "$R/config.sh" --unattended --replace --url https://github.com/paranjko/external-test-lab \
    --token "$token" --name node15-drift --labels devnet-drift --no-default-labels --disableupdate --work _work
  chown root:root "$R"
  find "$R" -maxdepth 1 -type f -name '.*' -exec chown root:root {} +
  registration
  systemctl enable --now gha-runner.service
  baseline
}

# The runner reads its registration through the gha-runner group.
registration() {
  chown root:gha-runner "$R"/.runner "$R"/.credentials*
  chmod 0640 "$R"/.runner "$R"/.credentials*
}

baseline() {
  find "$R" "$V" "$D/hooks" "$D/ssh_config" "$D/known_hosts" /etc/systemd/system/gha-runner.service \
    /etc/systemd/system/drift-* -path "$R/_work" -prune -o -path "$R/_diag" -prune -o -type f -print0 |
    sort -z | xargs -0 sha256sum >"$D/baseline.sha256.new"
  mv "$D/baseline.sha256.new" "$D/baseline.sha256" && chmod 0600 "$D/baseline.sha256"
  echo "baseline: $(wc -l <"$D/baseline.sha256") files"
}

case "${1:-}" in
  setup) setup ;;
  register) register ;;
  baseline) baseline ;;
  *) sed -n '2,5p' "$0" >&2; exit 2 ;;
esac
