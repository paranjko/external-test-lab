# Build comparison

Step 6 of the [defect hunting methodology](../methodology/defect-hunting.md): two samples of one stand in one report. A pair is a build and its baseline build in the same minutes, or the stand before and after an update. Python 3.10+, standard library only. It reads the outputs of the [Host Behavior Analyzer](../host-behavior-analyzer) and the [Economic Auditor](../economic-auditor) and touches no host.

| Section | Both sides show | Source |
|---|---|---|
| Conditions | build, node, admission limit, epochs, time, the actual request rate per model, the hosts that won an attempt for each model outside and inside PoC windows | the command line; `hba.py --json` |
| Client | sent, completed share, first token and total p50 and p95, refusals by type | `hba.py --json` |
| Requests in the gateway log | requests, served share, attempts per request, requests with more than one attempt | `hba.py --json` |
| Hosts, hosts per epoch | attempts, won share, empty answers, failures that reached the client, longest pause; assigned nonces, misses, invalid answers | `hba.py --json` |
| Quarantine | events, applied, seconds held, statuses, per model and mechanism | `hba.py --json` |
| Money | escrows and their builds; the statuses and the difference of each check | `ea.py check --json` |
| Gateway process | restarts, RSS at the start and at most, limiter refusals | health lines of [snapshots.sh](../gateway-accounting/snapshots.sh) |

There is no threshold and no verdict: each value is A / B, shares also as B − A in percentage points. A condition that differs between the sides is listed under the table, so its effect is not put on the build. The request rate is requests in the analysed epochs over their length, from the gateway log and from the client records. Epoch rows of a side are summed; a percentile is shown only where the side has one row, so run `hba.py` with `--by run`. Load streams stay apart when both sides name the same ones. Money and the gateway process are `SKIP` without their input. CPU is not in the health lines and is not compared.

## Run

```bash
python3 testing/build-compare/compare.py \
  --a 6.0.3 --a-node node0 --a-limit 100 --a-hba a/hba.json --a-ea ea.json --a-gateway gdc-node0 --a-health snapshots.log \
  --b 6.1.0-rc3 --b-node node2 --b-limit 5 --b-hba b/hba.json --b-ea ea.json --b-gateway gdc-node2 --b-health snapshots.log \
  --json compare.json > compare.md
```

A is the baseline sample, B the sample under test. `--a-gateway` selects the escrows and the health lines of one gateway when a report holds two. Each side takes the escrows of its own epochs and the health lines of its own time, so one report and one log serve both sides.

## Self-test

```bash
python3 -m unittest discover -s testing/build-compare -p 'test_*.py'
```
