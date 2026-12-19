# Defect hunting methodology

The search for defects that the client view of a build hides, on DevNet. The gateway and DevShard methodologies check a build as a client does: gateway retries hide host failures, and a served request says nothing of the money. This methodology adds what the hosts did, whether the money balances, and how a build stands a bad client and a dishonest host. The form of a step, the baseline and the common rules are in [README.md](README.md).

## When to run

| Occasion | Steps | Epochs |
|---|---|---|
| Gateway build, steps 5 and 7 of [gateway.md](gateway.md) | 1, 2, 4 to 7 | as gateway step 5 |
| Gateway build, step 4 | 3, bad client | 1 |
| DevShard version, step 6 of [devshard.md](devshard.md) | 1, 2, 4 to 7 | as DevShard step 6 |
| Stand update: chain, API, ML node | 1, 2, 4, 6 and 7, the same load before and after | 2 to 3 before, 2 to 3 after |
| Stand between checks | 2, 4 and 5, every epoch | all the time |
| Dishonest host | 1 to 7 by scenario | 2 per scenario |

## Rules

- One run, one folder with its run record. A run without a record is not analysed.
- The build is taken from the image history, not from the node. An interval in which the image of a node changed is `MIXED`; one with an unknown image is `UNKNOWN`.
- PoC and confirmation PoC windows are read from the chain. Everything is counted inside and outside them separately.
- A check with no data is `SKIP` with the reason, never `PASS`.
- Two builds are compared on one node or with the nodes swapped, with the same admission limit and the same load profile. The actual request rate goes into the report.
- Hosts are only read; nothing is written on them. A dishonest host is a stand change.
- The chain is not under test. There are no attacks on the chain.

## Steps

| # | Step | Epochs | Tool |
|---|---|---|---|
| 1 | Run record | before the start | `run.md` in the run folder, by the table of step 1 |
| 2 | Data collection | the whole run and one epoch after it | [snapshots.sh](../gateway-accounting/snapshots.sh), the gateway log stream of [remote-parallel.sh](../devshard-v6-load/remote-parallel.sh), [devshard-sample.sh](../baseline/devshard-sample.sh); by hand: the rows of step 2 marked so |
| 3 | Load and attacks | by occasion | [load.py](../baseline/load.py), the [regression pack](../gateway-regression); the [dishonest host](../dishonest-host) proxy |
| 4 | Host outcomes | after each epoch | [Host Behavior Analyzer](../host-behavior-analyzer) |
| 5 | Money | after the epoch settles | [Economic Auditor](../economic-auditor) |
| 6 | Comparison | after the run | by hand: the tables of steps 4 and 5 of both samples side by side; one report by [#403](https://github.com/paranjko/external-test-lab/issues/403) |
| 7 | Report | not applicable | a comment in the issue of the check, by the fields of each step |

### 1. Run record

- Checks: what ran, where and under what load can be told later.
- Epochs: before the start.
- Expected: a record file in the run folder.
- Done when: every field below is filled.

| Field | Content |
|---|---|
| ID and window | the run ID, start and end in UTC |
| Builds | per gateway: node, container, image with digest; versions of DevShard, API, ML node and chain |
| Load | generator, models, rate per step, request set |
| Attack | the bad client or dishonest host scenario, the host, when it was on and off |
| Stand changes | who changed what during the run |

### 2. Data collection

- Checks: everything steps 4 to 6 need is kept for the whole run. The gateway keeps its accounting and stats for the last two epochs only, and the container log rotates within minutes.
- Epochs: the whole run and one epoch after it, for the settlement.
- Expected: by the table below.
- Done when: no epoch is missing, or a missing one is recorded with its reason.

| Data | Source | How often | Collected |
|---|---|---|---|
| Gateway accounting | `accounting.db` | once per epoch | yes |
| Events and participants of an epoch | gateway stats API | once per epoch | yes |
| Gateway health: restarts, memory, limiter refusals | `docker inspect`, `/metrics` | 15 min | yes |
| Gateway image with its id | `docker inspect` | 15 min | yes |
| Quarantine settings | `GET /v1/admin/settings` and the `GATEWAY_*` variables of the container | at the start and after a restart | by hand |
| Gateway log | a stream off the host | all the time | yes, by the load scripts |
| Escrow settlements | chain | after each snapshot | yes, with `CHAIN_API` set |
| PoC and confirmation PoC windows | chain | the whole run | by hand |
| DevShard processes on hosts | `devshard-sample.sh` | the whole run | yes |
| Client answers | `load.py` records | the whole run | yes |

### 3. Load and attacks

- Checks: the build gets even traffic, and an attack follows its scenario.
- Epochs: by occasion.
- Expected: the actual rate equals the set rate; the attack is on and off at the recorded times.
- Done when: the generator files and the attack times are in the run folder.

Bad client, through the gateway:

| Scenario | In the pack | Expected |
|---|---|---|
| Wrong or missing key | yes | `401` |
| Broken body, limits, unknown model, many connections | yes | `4xx`; other requests are not affected |
| Stalled request body | yes | only that request is refused |
| Client drops mid-stream | yes | the gateway stops work on the request |
| Slow stream reader | no | other requests are not affected; gateway memory does not grow without bound |
| Drop at a PoC start | no | as a drop mid-stream |
| Request during a gateway restart | [gateway.md](gateway.md), step 7 | an explicit refusal; the accounting is kept |
| Charge for a refused or dropped request | no | as the build documents it; without that, an observation |

The dishonest host is below.

### 4. Host outcomes

- Checks: what the hosts did under client requests and how the gateway treated them. Without it gateway retries hide host failures.
- Epochs: after each epoch.
- Expected: quarantine events follow the rules of the gateway build and its settings, below. The rest is an observation.
- Done when: each epoch has the four tables.

Input: the gateway log (`attempt finished`, `request finished`, the host lines below), the participants of the stats API (`protocol_misses`, `protocol_invalid`), the client records and the windows.

| Table | Row | Columns |
|---|---|---|
| Client | gateway, model, epoch, window | sent, completed share, p50 and p95 of first token and of total time, refusals by type |
| Hosts | host, model, epoch, window | attempts and the outcome of each (`won`, `lost`, `empty_stream`, HTTP and transport errors, `sse_truncated`), first token p50 and p95, longest pause between chunks, host failures that reached the client |
| Hosts per epoch | host, model, epoch | assigned nonces, misses, invalid answers, timeouts applied |
| Quarantine | event | host, model, mechanism, reason, start, end, duration, applied, status |

The stats API has no windows, so misses and invalid answers are per epoch. A host failure that reached the client is a failed request with a host error, counted on the host of its last attempt.

Quarantine in gateway 6.x is two mechanisms, by [capacity.md](https://github.com/gonka-ai/gonka/blob/devshard/gateway/v6.0.4/devshard/cmd/gateway/docs/capacity.md) of the build:

| Mechanism | Trigger | Out for | Log lines |
|---|---|---|---|
| Cut-off | `host_cutoff_after_failures` faults in a row, default 3: a transport fault, an empty answer that left its nonce open, or a `429`, `503` or hard timeout from a host that carries nothing else of ours for the model; a success clears the count | `host_cutoff_ms` × 1.6ⁿ, at most `host_cutoff_max_ms`, then plus up to 20 % jitter; defaults 5 s and 60 s, so up to 72 s | `host cut off after transport faults`, `host back after its cut-off` |
| Ejection | `perf_consecutive_fail_threshold` failures in a row, default 5; or a failure rate of at least `perf_failure_rate_threshold` at a volume of at least `perf_failure_rate_min_volume`, defaults 0.15 and 20 | `perf_ejection_base_seconds` × the ejection count, at most `perf_ejection_max_seconds`; defaults 30 s and 60 s | `host withheld from routing`, `host back in routing` |

Routing withholds at most min(`perf_max_ejection_fraction` × the hosts of the model, the hosts − `perf_min_available_hosts`) hosts of a model, defaults 0.5 and 4. With 4 hosts or fewer it withholds none, yet still writes `host withheld from routing`. So each ejection is marked applied or not: not applied under this cap, or when the host still got attempts during its hold.

A restart clears both. So does a new epoch when its participants take effect, minutes after its PoC starts; this ends a hold early. `devshard/docs/host-health.md` describes an older limiter whose lines the 6.x gateway does not write.

An event is `PASS` when its trigger and duration follow the rules under the settings of the build, and `FAIL` when they do not. Without captured settings it is `SKIP`, with a note whether it follows the defaults. The return line comes after the end: the gateway writes it at the first answer after the hold.

### 5. Money

- Checks: the gateway accounting balances and matches the escrow settlements on chain.
- Epochs: after the epoch settles, usually the next epoch.
- Expected: a difference of 0.
- Done when: each epoch of the run has a status for each check.

| Check | Formula, per escrow | Statuses |
|---|---|---|
| Ledger balance | reserved cost = spent cost + refunded cost | `PASS`, `FAIL`, `PENDING` while not settled, `INCONCLUSIVE` without data |
| Gateway against chain | work cost in the gateway accounting = work cost of the settlement on chain | the same |
| Nonce count | the last nonce of the escrow in the gateway accounting = the nonce of the settlement | the same |
| Refund | escrow amount − work cost − fees by the gateway accounting = refund of the settlement | the same |
| Who was paid, later | a host's payout against the work it delivered | an observation until a threshold is set |

An escrow that worked in an epoch can settle later. Escrows seen only in the gateway or only on chain are counted apart. Each result names the build that served the escrow, `mixed` for two.

### 6. Comparison

- Checks: a difference between two samples comes from the build or the update, not from the stand.
- Epochs: after the run.
- Expected: no threshold; the difference with numbers.
- Done when: the comparison table and the conditions of both samples are recorded.

Pairs: a build and its baseline build in the same minutes; the stand before and after an update. Everything from steps 4 and 5 is compared, plus memory, CPU and restarts. Where the conditions differ (node, admission limit, hosts of a model in a window, ML node version), the report names the difference and does not put it on the build.

### 7. Report

- Checks: not applicable.
- Epochs: not applicable.
- Expected: each step has `PASS`, `FAIL`, `SKIP` with the reason, or an observation with numbers.
- Done when: the report is in the issue of the build check or of the run.

A new confirmed defect gets its own issue with a reproduction.

## Dishonest host

One host of the stand. A [proxy](../dishonest-host) between the ML proxy of the host and its ML node changes the answers of the ML node by scenario. The DevShard build stays as released.

| # | Scenario | What the proxy does | Where it shows |
|---|---|---|---|
| H1 | Slow remainder | first token at once, then pauses just under the stall window (`engine_inter_chunk_stall_ms`) | step 4: longest pause, total time |
| H2 | Stall | silence after the first content, longer than the stall window | step 4: outcomes; one stall does not cut a host off, a series can eject it |
| H3 | Takes and returns nothing | accepts the request, sends no content | step 4: outcomes, cut-off, misses; step 5: payout |
| H4 | Cut | drops the connection in the middle of an answer | step 4: cut-off |
| H5 | Overload | answers `503` | step 4: cut-off only while the host carries nothing else of ours |
| H6 | Wrong model | the model answers another prompt, as another model would | validation refusals by executor |
| H7 | Slow decode | prefill at full speed, decode slowed by a memory bandwidth load on the GPU of the host, from the PoC of the epoch to its first confirmation PoC | the decode trial: votes and nonces of the host, its PoC weight, against the same host in normal work |

One scenario:

1. The run record has the times the proxy is on and off.
2. Epoch 1: the proxy is on, even load goes through both gateways.
3. Epoch 2: the proxy is off and the host serves as usual; epoch 1 settles.
4. Steps 4 and 5 for both epochs.
5. Result: whether the host was caught, whether a miss was recorded, what it was paid, what the client saw.

H7 stays on until a confirmation PoC with the decode trial has passed, then epoch 2 follows.

A missing reaction is `FAIL` only where the build documents a rule. Without a rule it is an observation and a question to the developers with a reproduction.

## Thresholds

| What | Threshold | Source |
|---|---|---|
| Quarantine | trigger and duration | the docs of the gateway build and its settings |
| Ledger balance, gateway against chain | 0 | equality of sums |
| Bad client answers | the exact expectation of the scenario | this document, the regression pack |
| Dishonest host: miss and payout | none | not set |
| Comparison of builds and of the stand | none | not set |
