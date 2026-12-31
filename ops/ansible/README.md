# DevNet operations with Ansible

`inventory/hosts.yml` lists the hosts, `inventory/group_vars/all/versions.yml` what they run.

| Playbook | Does |
|---|---|
| `epoch-watch.yml` | installs the [epoch watch](../../testing/epoch-watch) and its timer on the monitoring host, and its read-only SSH key on the hosts with a gateway |
| `monitoring-targets.yml` | writes the Prometheus target files on the monitoring host from the host list |
| `nginx.yml` | sets the ML proxy image from `versions.yml` on validator and ML hosts and recreates only that container |
| `edge.yml` | on validators published over https: Caddy sends PROXY protocol to the proxy-router, which trusts it from the Docker network gateway; starts Caddy where none runs; on a host with `direct_port` the proxy-router also listens on that public port and expects no PROXY protocol; restarts only in the Inference phase |
| `host-prep.yml` | prepares a host: Docker, NVIDIA driver and container toolkit on GPU roles, firewall; on GPU roles the driver and the kernel are left out of automatic updates |
| `harden.yml` | on every host: SSH by key only, fail2ban; then checks the settings in force; a new host gets it after `host-prep.yml` |
| `logs-store.yml` | on the monitoring host: Loki keeps 7 days of logs for the internal Grafana; a TLS push port with a password, open to the stand hosts only |
| `logs-agent.yml` | Alloy on the stand hosts sends container logs and kernel and dockerd warnings to the store with secrets masked; needs `logs-store.yml` first |

```bash
./run.sh monitoring-targets.yml --check --diff   # show the difference, change nothing
./run.sh monitoring-targets.yml                  # apply
./run.sh host-prep.yml -l node15 --check --diff  # one host
```

`run.sh` builds a pinned Ansible image and uses the caller's SSH config. Host `nodeN` is reached as `gdc-nodeN`. The firewall allows the monitoring host. `ml_for` in the host list opens the ML ports of an ML host to its validator and the callback port of the validator to that ML host. The addresses come from DNS at run time.

A new NVIDIA driver stops the run: reboot the host and run the playbook again.

`edge.yml` replaces the Caddy it started when `caddy_image` in `versions.yml` changes; run it one host at a time with `-l`.

`-e logs_remove=true` takes the log store or agent away, `-e logs_remove_data=true` also the stored logs, the push password and the CA. `tests/test-logs-local.sh` checks the log pipeline in local Docker.
