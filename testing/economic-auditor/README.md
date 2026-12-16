# Economic Auditor

Step 5 of the [defect hunting methodology](../methodology/defect-hunting.md): per escrow, whether the gateway accounting balances and matches the escrow settlement on chain. Python 3.10+, standard library only. It reads the files of a run folder of [snapshots.sh](../gateway-accounting/snapshots.sh) and touches no host.

| Check | Per escrow | Source |
|---|---|---|
| Balance | reserved = spent + refunded, over the slots of `accounting_money` | the last dump with the escrow |
| Work | spent = `total_payout` − `fees` of the settlement | the dump; `settlements.jsonl`, saved by `fetch` |
| Nonce count | `latest_nonce` = `nonce` of the settlement | the dump; `settlements.jsonl` |
| Refund | amount − spent − fees = `remainder` of the settlement; fees = creation fee + `fee_per_nonce` × (`latest_nonce` − `finalize` service nonces) | the dump; amount and creation fee from the chain at creation; `settlements.jsonl` |

Each check gets `PASS`, `FAIL`, `PENDING` or `INCONCLUSIVE`, and so does the escrow, by the worst of the four. The accounting is final when the escrow is retired and holds no nonce costs. A balance difference already folded is `FAIL` before that; otherwise `PENDING`, or `INCONCLUSIVE` when a later dump shows the gateway dropped the escrow. The three checks against the chain: `PENDING` until settled or final, `INCONCLUSIVE` when the chain was not read, was settled twice, the id is of another epoch, or a value was not saved. A refund `FAIL` shows how much of the difference is fees. A run without escrows is `NO ESCROWS`, not `PASS`.

The build of an escrow is the image the gateway ran from the escrow's creation to its settlement on chain. It is taken from the `| image` part of the health lines, or from `--builds` for runs without it. Two builds are `mixed`. Between consecutive dumps, each change of a slot's balance is listed with the nonce that left the held costs with that reserved and spent, when exactly one did.

An escrow the gateway's address created on chain in the epochs of its dumps, but in none of them, is listed as only on chain, `INCONCLUSIVE`.

## Run

```bash
CHAIN_API=https://node0.gonka-dev.net/chain-api python3 testing/economic-auditor/ea.py fetch <run dir>
python3 testing/economic-auditor/ea.py check <run dir> --epochs 534-536 --json ea.json > ea.md
```

`fetch` reads the creation, the creation fee of the params at its height, and the settlement with its nonce of every escrow in the dumps, and of every other escrow their creators made in those epochs, whose settlement or any of these values is not saved yet, and appends them to `<run dir>/settlements.jsonl`; `snapshots.sh` runs it after each snapshot when `CHAIN_API` is set. `--epochs` selects escrows by creation epoch, `--gateway` by the host name of the dump files. `--builds` is a TSV of host, UTC since and build. Exit code: 0 `PASS`, 1 `FAIL`, 2 otherwise.

## Self-test

```bash
python3 -m unittest discover -s testing/economic-auditor -p 'test_*.py'
```
