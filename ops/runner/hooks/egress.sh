#!/usr/bin/env bash
# The runner user may reach only GitHub on 443, the hosts on their SSH port and their public API
# on 80 and 443 (the edge role reads the epoch phase from the controller).
set -euo pipefail
gh4=() gh6=() nodes=() web=() dns=()
while read -r cidr; do
  if [[ "$cidr" == *:* ]]; then gh6+=("$cidr"); else gh4+=("$cidr"); fi
done < <(curl -fsS --retry 3 https://api.github.com/meta \
  | python3 -c 'import json,sys; m=json.load(sys.stdin); print("\n".join(sorted({c for k in ("web","api","git","actions") for c in m.get(k, [])})))')
while read -r host port; do
  for ip in $(getent ahostsv4 "$host" | awk '{print $1}' | sort -u); do nodes+=("$ip . $port") web+=("$ip"); done
done < <(awk '$1 == "HostName" {h=$2} $1 == "Port" {print h, $2}' /etc/drift/ssh_config)
mapfile -t web < <(printf '%s\n' "${web[@]}" | sort -u)
mapfile -t dns < <(awk '$1 == "nameserver" && $2 !~ /:/ {print $2}' /etc/resolv.conf)
(( ${#gh4[@]} && ${#gh6[@]} && ${#nodes[@]} && ${#dns[@]} )) || { echo "empty GitHub, host or resolver list" >&2; exit 1; }
join() { local IFS=,; echo "$*"; }
nft -f - <<EOF
table inet drift_egress
delete table inet drift_egress
table inet drift_egress {
  set github4 { type ipv4_addr; flags interval; auto-merge; elements = { $(join "${gh4[@]}") } }
  set github6 { type ipv6_addr; flags interval; auto-merge; elements = { $(join "${gh6[@]}") } }
  set dns { type ipv4_addr; elements = { $(join "${dns[@]}") } }
  set nodes { type ipv4_addr . inet_service; elements = { $(join "${nodes[@]}") } }
  set web { type ipv4_addr; elements = { $(join "${web[@]}") } }
  chain out {
    type filter hook output priority 0; policy accept;
    meta skuid != "gha-runner" accept
    oif "lo" accept
    ct state established,related accept
    ip daddr @dns meta l4proto { tcp, udp } th dport 53 accept
    ip daddr @github4 tcp dport 443 accept
    ip6 daddr @github6 tcp dport 443 accept
    ip daddr . tcp dport @nodes accept
    ip daddr @web tcp dport { 80, 443 } accept
    log prefix "drift-egress drop " drop
  }
}
EOF
