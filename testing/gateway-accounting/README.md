# Gateway accounting snapshots

Read only. Saves each gateway's accounting ledger once per epoch, so the [Economic Auditor](../economic-auditor) can compare it with the escrow settlements on chain. The gateway keeps the ledger and its stats API only for the last two epochs.

| File | What |
|---|---|
| `snapshots.sh` | Per gateway host: a dump of `accounting.db` at start and about 45 min after each epoch switch, plus `events` and `participants` of the two previous epochs from the stats API. Every poll (15 min) one health line per host: restarts, start time, memory, RSS, `devshard_gateway_limit_rejections_total` and the image with its id |

## Run

```bash
./snapshots.sh <out dir> 2026-12-11T12:00:00Z \
  gdc-node0:gateway-v6:/srv/gateway-v6/state/accounting.db \
  gdc-node2:gateway-v61:/srv/gateway-v61/state/accounting.db | tee -a <out dir>/snapshots.log
```

Each target is `ssh host:container:database path`. The epoch is read from the first target. It stops at the given UTC time or when `<out dir>/STOP` exists. A `WARN` line marks epochs that passed between two polls without a snapshot. A snapshot with a failed dump or stats request is logged as `FAIL` and taken again at the next poll; the dump reads the database in one transaction. Ports: `STATS_PORT` (19146), `METRICS_PORT` (18146); timing: `POLL` (900 s), `SETTLE` (2700 s). `EVERY=1` dumps at every poll instead of once per epoch; `FROM` (UTC) delays the start. With `CHAIN_API` set, the [Economic Auditor](../economic-auditor) `fetch` saves the escrow settlements into `<out dir>/settlements.jsonl` after each snapshot and at the stop.

Nothing is written on the hosts: the database is opened read only and the dump goes over ssh to the output directory.
