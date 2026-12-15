# Economic Auditor

Step 5 of the [defect hunting methodology](../methodology/defect-hunting.md): per escrow, whether the gateway accounting balances and matches the escrow settlement on chain. Python 3.10+, standard library only. It reads the files of a run folder of [snapshots.sh](../gateway-accounting/snapshots.sh) and touches no host.

| Check | Per escrow | Source |
|---|---|---|
| Balance | reserved = spent + refunded, over the slots of `accounting_money` | the last dump with the escrow |
| Against chain | spent = `total_payout` − `fees` of the settlement | `settlements.jsonl`, saved by `fetch` |

Each check gets `PASS`, `FAIL`, `PENDING` or `INCONCLUSIVE`, and so does the escrow, by the worse of the two. The accounting is final when the escrow is retired and holds no nonce costs. A balance difference already folded is `FAIL` before that; otherwise `PENDING`, or `INCONCLUSIVE` when a later dump shows the gateway dropped the escrow. Against chain: `PENDING` until settled or final, `INCONCLUSIVE` when the chain was not read, was settled twice, or the id is of another epoch. A run without escrows is `NO ESCROWS`, not `PASS`.

The build of an escrow is the image the gateway ran from the escrow's creation to its settlement on chain. It is taken from the `| image` part of the health lines, or from `--builds` for runs without it. Two builds are `mixed`. Between consecutive dumps, each change of a slot's balance is listed with the nonce that left the held costs with that reserved and spent, when exactly one did.

An escrow the gateway's address created on chain in the epochs of its dumps, but in none of them, is listed as only on chain, `INCONCLUSIVE`. The nonce count is not checked.

## Run

```bash
CHAIN_API=https://node0.gonka-dev.net/chain-api python3 testing/economic-auditor/ea.py fetch <run dir>
python3 testing/economic-auditor/ea.py check <run dir> --epochs 534-536 --json ea.json > ea.md
```

`fetch` reads the creation and the settlement of every escrow in the dumps, and of every other escrow their creators made in those epochs, whose settlement is not saved yet, and appends them to `<run dir>/settlements.jsonl`; `snapshots.sh` runs it after each snapshot when `CHAIN_API` is set. `--epochs` selects escrows by creation epoch, `--gateway` by the host name of the dump files. `--builds` is a TSV of host, UTC since and build. Exit code: 0 `PASS`, 1 `FAIL`, 2 otherwise.

## Self-test

```bash
python3 -m unittest discover -s testing/economic-auditor -p 'test_*.py'
```
