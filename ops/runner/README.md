# Drift-check runner

A self-hosted runner on node15 runs `.github/workflows/drift-check.yml` once a day. GitHub drops most scheduled runs, so the workflow is scheduled every hour: the first scheduled run of the day that succeeds checks the hosts, and later ones stop at the gate job. The workflow runs the playbooks of `ops/ansible` in check mode against all hosts except the `detached` group. A difference opens an issue, or adds a comment to the one already open. Every run, clean or not, also posts a short line to Telegram. The issue lists hosts and task names only; the full output with diffs stays in `/var/lib/drift` on node15 for 30 days. A difference from `harden.yml` is not listed in the issue: the Telegram message names its log on node15.

| File | Does |
|---|---|
| `hooks/job-started.sh` | refuses every job except `drift` of `drift-check.yml` from `main`, by schedule or by hand; asks for the key for that job |
| `hooks/job-completed.sh` | drops the key and empties the work and home folders |
| `hooks/reset.sh` | before each runner start: kills the runner user's processes, empties its work and home folders |
| `hooks/key.sh`, `hooks/ask-key.sh` | as root, on a request from inside the running job: kills runner-user processes left outside it, loads the key into the agent if the installed files match the baseline, drops it after |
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

After any change to the installed files, run `install.sh baseline`, or the key is not loaded.

## Run by hand

Start `drift-check` from `main` in the Actions tab. A run by hand always checks the hosts and does not count as the scheduled run of the day.
