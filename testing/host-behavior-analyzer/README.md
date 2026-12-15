# Host Behavior Analyzer

Step 4 of the [defect hunting methodology](../methodology/defect-hunting.md): for each epoch of a run, what the client got and what each host did. Python 3.10+, standard library only. It reads the files of a run and touches no host.

| Table | Source |
|---|---|
| Client: sent, completed share, first token and total p50 and p95, refusals by type | `load.py` records |
| Requests: outcomes, attempts per request | gateway log: `request finished`, `attempt finished` |
| Hosts: attempts and their outcomes, first token, longest pause, host failures that reached the client | gateway log |
| Hosts per epoch: assigned nonces, misses, invalid answers, timeouts applied | stats API participants from [snapshots.sh](../gateway-accounting/snapshots.sh) |
| Quarantine: cut-off and ejection events against the rules and settings of the build, and whether routing applied an ejection | gateway log, settings |

Tables are split by epoch and by window: outside, PoC, confirmation PoC. An epoch starts at its PoC start. A host failure that reached the client is a failed request with a host error (`empty content stream`, `every attempt failed`, `winner failed after streaming started`, `host stopped before the answer finished`), counted on the host of its last attempt. An epoch reset ends a quarantine early, by design. A restart does too, but the log has no line for it. An ejection is not applied when the pool cap leaves every host of the model in routing; the hosts of a model are those that got attempts in the epoch. Attempts sent to a host during its hold are counted from their finish time and duration.

## Run

```bash
python3 testing/host-behavior-analyzer/hba.py --log gateway.log.gz --windows windows.tsv \
  --to 2026-12-11T06:07:45Z --client 'mirror/*/*/requests-*.jsonl' --target node2 \
  --participants 'ledger/gdc-node2-participants-*.json' --settings settings.json --json hba.json > hba.md
```

`--windows` is a TSV with the columns `window` (`<epoch>-PoC` or `<epoch>-cPoC/<n>`), `start_utc` and `end_utc`. `--to` ends the last epoch. `--by run` sums the epochs. `--settings` is a JSON object of the quarantine settings named in the methodology, per model under `models`. Without it every quarantine event is `SKIP`, with a note whether it follows the defaults. A `.gz` log cut while copying is read up to the cut, and the output says so.

## Self-test

```bash
python3 -m unittest discover -s testing/host-behavior-analyzer -p 'test_*.py'
```
