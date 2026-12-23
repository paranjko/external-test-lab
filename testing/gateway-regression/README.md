# Gateway regression pack

Smoke (step 2) and regression (step 4) checks of the [gateway methodology](../methodology/gateway.md), sent to a deployed gateway as a client over HTTPS. Python 3.10+, standard library only, no SSH.

| Group | Checks | Expected |
|---|---|---|
| `smoke` | one request per model, with and without streaming | `200` with content or reasoning text and a finish reason; the stream ends with `[DONE]` |
| `keys` | a wrong key; no key | `401`; `401` or `403` |
| `bad-client` | 23 malformed bodies, then a normal request; 8 connections at once with one key | a `4xx` for each body, never `5xx`; then `200`; every connection `200` or `429` |
| `admin` | admin routes with no key, a wrong key and the client key; `..`, `//` and case tricks on their paths; `/metrics` with its key; with the admin key: `/v1/admin/state`, an unknown escrow | closed (`401`, `403` or `404`, no admin body); `200` with `devshard_` metrics; `200`, `404` |
| `body-stall` | one request whose body stalls for 40 s, then 3 requests on that connection and 20 on new ones | only the stalled request is refused; with the admin key, `devshard_http_requests_total{status="400"}` grows |
| `cache` | the same request twice, with and without streaming | the repeat returns the first answer's id; with the admin key, `devshard_gateway_cache_hits_total` grows by 2 |
| `stream-drop` | the client closes a stream after the first content | the next request gets `200` |
| `hard-prompts` | the two prompts of `hard-prompts.jsonl`, 50 times each, sent at once to the build and the baseline build | no verdict: answered, empty and refused counts of both builds (`INFO`); a prompt whose model the build does not serve goes to its first model |
| `slow-reader` | per model: a stream whose client stops reading for 30 s after the first content, with a 4 KiB receive buffer, then reads the rest; then a normal request | no verdict for the stream: it went on to `[DONE]` or was cut, with bytes and seconds (`INFO`); the next request gets `200` |
| `poc-drop` | up to 4 streams per model kept open from 30 s before the next PoC start, all dropped one block before it, those still waiting for an answer too, since the start itself ends the streams of a host the chain did not keep (`finish_reason` `abort`); a request to every model every 3 s until 30 s after the start | per model: a `200` after the start and 0 `no escrow capacity` answers since the drop; `SKIP` when no stream was open at the drop or the chain kept no node of the model |
| `poc-start` | a request to every model every 3 s, from 30 s before to 30 s after the next PoC start, read from the chain | per model: 0 `no escrow capacity` answers and a `200` after the start, counts before and after it; `SKIP` for a model the chain kept no node of on inference for that PoC (`preserved_nodes_snapshot`) |

While a PoC is under way, from its start to the end of `set_new_validators_delay` by the chain parameters, a model the chain kept no node of on inference gets `SKIP` in every group but `poc-start`, and the other groups use the models it kept; this needs `GATEWAY_CHAIN_RPC` and `GATEWAY_CHAIN_API`. A check the client cannot see, such as a log line, is not part of the pack. `slow-reader`, `poc-start` and `poc-drop` run only when named with `--group`; the two PoC groups wait up to 3 h for the next PoC start, each for its own. The prompts of `hard-prompts.jsonl` are two load dataset rows that drew empty answers through the gateway, with names, brand and links replaced.

## Run

```bash
export GATEWAY_URL=https://<gateway> GATEWAY_CLIENT_KEY=<client key>
export GATEWAY_ADMIN_KEY=<admin key>          # optional
python3 testing/gateway-regression/gateway_regression.py --report report.json
```

`GATEWAY_ADMIN_URL` sets where admin routes answer if not at `GATEWAY_URL`; `GATEWAY_METRICS_KEY` is the bearer for `/metrics` when it differs from the admin key; `GATEWAY_MODELS` limits the models (comma-separated, default `/v1/models`). `hard-prompts` needs `GATEWAY_BASELINE_URL` and `GATEWAY_BASELINE_CLIENT_KEY`; `poc-start` and `poc-drop` need `GATEWAY_CHAIN_RPC` and `GATEWAY_CHAIN_API`. `--group` runs one group; `--help` lists the counts. Exit `0` with no `FAIL`, `1` otherwise. Without `GATEWAY_URL` or `GATEWAY_CLIENT_KEY` every check is `SKIP`. Keys are read only from the environment, are sent only over `https://` (`http://` only to `127.0.0.1`) and are replaced by `***` in every field of the output and the report.

## What a request was charged

`--requests FILE` writes every chat request to the checked gateway as a JSON line: group, request id, model, time, status, how it ended for the client (`answered`, `refused`, `dropped`, `cut`, `no answer`), the `finish_reason` and the answer id. `charges.py` joins that file with the gateway log and with ledger dumps of [snapshots.sh](../gateway-accounting):

```bash
python3 testing/gateway-regression/charges.py --requests requests.jsonl \
  --log gateway.log.gz --dump gdc-node0-accounting-e544-1211-0502.sql.gz > charges.md
```

| Table | Rows | Columns |
|---|---|---|
| Charged by outcome | group of the pack and outcome in the gateway log: `served`, `failed_mid_stream: context canceled`, `failed_before_first_byte: no escrow capacity`, `limiter 429: queue_depth`, `body not received 400: connection closed` and the rest | requests, nonces they took, nonces found in the ledger, reserved and charged ngonka, output tokens |
| Streams the client dropped or read slowly | one per stream | its end for the client, its outcome in the log, its nonces and their ledger rows |

The client key of the run is found by the answer ids, so use a key that nothing else uses; a request with no answer id gets the group that was running at its time. The ledger drops the costs of a settled escrow: take the dump in the epoch of the run (`EVERY=1`), and read the two nonce columns before the sums. `--key-id` with `--from` and `--to` reports a key and a time without a run file. No verdict.

## Workflow

`gateway-regression` runs the quick groups (`smoke`, `keys`, `admin`, `cache`, `stream-drop`) every hour, every group but `slow-reader` and `poc-drop` once a day, and the same on demand or when a gateway install sends the `gateway-installed` event; those two run by hand:

```bash
gh api repos/paranjko/external-test-lab/dispatches -f event_type=gateway-installed
```

A run with a `FAIL` posts the failed checks and the run link to Telegram.

| Setting | Kind | For |
|---|---|---|
| `GATEWAY_REGRESSION_URL`, `GATEWAY_REGRESSION_CLIENT_KEY` | secret | every group |
| `GATEWAY_REGRESSION_ADMIN_KEY`, `GATEWAY_REGRESSION_ADMIN_URL` | secret, optional | admin checks |
| `GATEWAY_REGRESSION_METRICS_KEY` | secret, optional | `/metrics` and the counters, if it has its own key |
| `GATEWAY_REGRESSION_BASELINE_URL`, `GATEWAY_REGRESSION_BASELINE_CLIENT_KEY` | secret, optional | `hard-prompts` |
| `GATEWAY_REGRESSION_TELEGRAM_TOKEN`, `GATEWAY_REGRESSION_TELEGRAM_CHAT_ID`, `GATEWAY_REGRESSION_TELEGRAM_THREAD_ID` | secret, optional | the alert |
| `GATEWAY_REGRESSION_LABEL` | variable, optional | the stand and build named in the alert, such as `node0 · 6.0.3` |
| `GATEWAY_REGRESSION_MODELS` | variable, optional | the models to check |
| `GATEWAY_REGRESSION_CHAIN_RPC`, `GATEWAY_REGRESSION_CHAIN_API` | variable | `poc-start`, the PoC phase in every run |

## Self-test

```bash
python3 -m unittest discover -s testing/gateway-regression -p 'test_*.py'
```

`stub_gateway.py` answers on 127.0.0.1 as the gateway does. Each check passes against it and fails against a stub with the matching fault: a wrong key accepted, a `500` for broken JSON, no cache, a stall that breaks later requests or is not refused, open admin routes, a path bypass, a drop or a slow reader that breaks later requests, `no escrow capacity` at the PoC start. `test_charges.py` checks `charges.py` on a made-up log and ledger. `test_alert.py` sends the alert to a local receiver. The alert is in Russian, for the team topic: the stand, the kind of run and its time, then each failed check in plain words with the gateway's reason and a count, then the run link; the gateway addresses never reach it.
