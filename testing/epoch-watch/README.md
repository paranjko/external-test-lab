# Epoch watch

Steps 2, 4 and 5 of the [defect hunting methodology](../methodology/defect-hunting.md) for every epoch, without a manual start. Python 3.10+, standard library only. A timer on the monitoring host starts one poll every 15 minutes:

1. A health line per gateway: restarts, memory, limiter refusals, image.
2. When a finished epoch is 45 min old: its PoC and confirmation PoC windows from the chain, its gateway log from Loki, the ledger, events and participants from each gateway host.
3. The [Host Behavior Analyzer](../host-behavior-analyzer) and the [Economic Auditor](../economic-auditor) on that epoch. The auditor reads the escrows of the epoch before it again, for any that settled late.

| In `/var/lib/epoch-watch` | What |
|---|---|
| `epochs.tsv` | one row per epoch and gateway: log lines, requests, served, the audit statuses of the escrows of the epoch, problems |
| `epochs/e<N>/hosts-<host>.md`, `money.md` | the full reports, also as `.json` |
| `epochs/e<N>/gateway-<host>.jsonl.gz`, `ledger/` | the collected data, 14 days |
| `watch.log` | health lines and every `FAIL` |
| `sent.json` | the last epochs Alertmanager has accepted; a message it did not accept goes with the next poll |

A part that failed is retried at the next poll. When the next epoch is due, the epoch is recorded with its reason in `problems`. After an outage the missed epochs are made up from Loki; the gateway keeps its stats for the last epochs only. A poll with a `FAIL` ends with exit code 1. A `FAIL` of the audit is a result, not a failed poll. Quarantine checks are `SKIP`: the settings need an admin key, which the watch does not have.

## Notifications

With `--alertmanager` the watch posts to Alertmanager, whose route decides where the message goes. An alert ends after an hour. A fact without data has no annotation.

| Alert | When | Annotations |
|---|---|---|
| `EpochWatchDaily`, one per gateway | the first poll after 01:00 UTC | `epochs`, `epochs_total`, `reported` (without problems), `requests`, `served_percent`, `failed_outside` (failed outside the PoC and confirmation PoC windows), `escrows`, `escrows_bad` (audit `FAIL`), `escrows_open` (not final or not readable) |
| `EpochWatchIncomplete`, one per gateway | an epoch is recorded without its full report | `problems` |

A watch that stopped cannot report itself. After each poll with exit code 0 the service touches `epoch_watch.prom`, whose age Prometheus reads through the node exporter. An age over 75 minutes means that the checks no longer work: a poll starts every 15 minutes and runs for an hour at most.

## Install

```bash
cd ops/ansible
./run.sh epoch-watch.yml -l node0,node2,node14 --check --diff
./run.sh epoch-watch.yml -l node0,node2,node14
```

The watched gateways are the hosts with a `gateway_container` in `ops/ansible/inventory/hosts.yml`. On these hosts the playbook installs [gate.py](gate.py) and one SSH key. The key works from the monitoring host only and runs nothing but the gate, which reads the ledger, the stats and the health of the gateway.

## Self-test

```bash
python3 -m unittest discover -s testing/epoch-watch -p 'test_*.py'
```
