# Drift-check runner

A self-hosted runner on node15 runs `.github/workflows/drift-check.yml` every night. The workflow runs the playbooks of `ops/ansible` in check mode against all hosts. A difference opens an issue, or adds a comment to the one already open. Every run, clean or not, also posts a short line to Telegram. The issue lists hosts and task names only; the full output with diffs stays in `/var/lib/drift` on node15 for 30 days.

| File | Does |
|---|---|
| `hooks/job-started.sh` | refuses every job except `drift` of `drift-check.yml` from `main`, by schedule or by hand |
| `hooks/reset.sh` | before each runner start: kills the runner user's processes, empties its work and home folders |
| `hooks/window.sh` | 02:00–03:30 UTC: checks the installed files, restarts the runner, holds the key in the agent |
| `hooks/egress.sh` | the runner user reaches only GitHub, DNS, the hosts' SSH port and their public API |
| `drift-ssh-gate`, `node-key.yml` | on the hosts: the key works from node15 only, without a terminal or forwarding, and every command is logged |
| `drift_summary.py`, `report.py` | collect what would change and report it |
| `notify.py` | posts the result to the Alerts topic in Telegram, from a GitHub-hosted runner |

## Install

Where: node15, as root, in a checkout of this repository at the commit to install.

```bash
ops/runner/install.sh setup
```

It prints the public key and the host key fingerprints. Compare the fingerprints with your own `known_hosts`. Ports other than 22 go in `/etc/drift/ssh_ports` as `node13 1099`; then run `setup` again.

Where: your checkout, with your own SSH access to the hosts.

```bash
ops/ansible/run.sh ../runner/node-key.yml -e '{"drift_key": "ssh-ed25519 AAAA...", "drift_from": "<node15 IPv4>"}'
```

Where: GitHub, Settings > Actions > Runners > New self-hosted runner: copy the token. Then on node15:

```bash
ops/runner/install.sh register
```

After any change to the installed files, run `install.sh baseline`, or the window stays closed.

## Run by hand

Where: node15, as root. The key is in the agent only inside the window.

```bash
systemctl start drift-window@open.service
```

Then start `drift-check` from `main` in the Actions tab. The window closes at 03:30 UTC, or with `systemctl start drift-window@close.service`.
