# Gateway build methodology

The check of a new gateway build on DevNet. The form of a step, the baseline and the common rules are in [README.md](README.md).

## Builds

| Build | When | Steps | Epochs |
|---|---|---|---|
| Preliminary | a test build from the developers: a fix or a small change | 1 to 5 | 2 |
| Release | a stable build for operators, shipped with a new DevShard version | 1 to 7 | 2 for steps 1 to 5, then 9 to 15 for the long load and steps 6 and 7 |

A build that fixes a defect found by the Lab always runs the check of that defect in step 4.

## Rules

- The build under test and the baseline build get the same prompt at the same moment. Otherwise an error can depend on the prompt, not on the gateway.
- Gateway logs are streamed to another machine from the start of a step. Container logs rotate within minutes.
- PoC and confirmation PoC windows are read from the chain. A window that overlaps the install is not counted.

## Steps

| # | Step | Epochs | Tool |
|---|---|---|---|
| 1 | What changed | before the install | [build intake](../build-intake) |
| 2 | Install and smoke | epoch 1 | the install instructions that come with the build; the `smoke` group of the [regression pack](../gateway-regression) |
| 3 | Checks of the changes | epoch 1 | made for the change |
| 4 | Regression | epoch 1; the PoC start check in epoch 2 | the [regression pack](../gateway-regression), also run in CI; the accounting by [defect-hunting.md](defect-hunting.md), step 5 |
| 5 | Load against the baseline | preliminary: epoch 2, whole; release: 6 to 12 | [stand-load](../devshard-v6-load/stand-load), [remote-parallel.sh](../devshard-v6-load/remote-parallel.sh), [remote-node-sampler.sh](../devshard-v6-load/remote-node-sampler.sh), [Host Behavior Analyzer](../host-behavior-analyzer) |
| 6 | Stress | 1 | [remote-steps.sh](../devshard-v6-load/remote-steps.sh) |
| 7 | Operational checks | 2 | [remote-wrapper-watch.sh](../devshard-v6-load/remote-wrapper-watch.sh) for the container state; no fault scenarios yet |

All steps run on DevNet. The build under test and the baseline build run on one node, or on two nodes swapped halfway, with the same admission limit and load profile. The changes are checked first: they are the reason for the build. Steps 3 and 4 run in parallel.

### 1. What changed

- Checks: what exactly is under test and what it is compared with.
- Epochs: before the install.
- Expected: the image with its digest, the commit, the baseline image and the list of changes are recorded.
- Done when: the checks for steps 3 and 4 are chosen from the list of changes.

### 2. Install and smoke

- Checks: the build starts and serves requests.
- Epochs: epoch 1, outside a PoC window.
- Expected: the container starts with no errors in its log. Then the smoke: escrows are created, one request per model passes with and without streaming, the request is accounted, escrow rotation works if it is enabled.
- Done when: every smoke check is `PASS`. The install time and the client error time are recorded.

The install is done by the instructions that come with the build. A build without them is installed as the previous one, and the differences are recorded.

### 3. Checks of the changes

- Checks: each change from step 1 does what it claims.
- Epochs: epoch 1.
- Expected: what the description of the change claims.
- Done when: each change has a record of what was checked and what was seen.

### 4. Regression

- Checks: what worked before still works, and no fixed defect is back.
- Epochs: epoch 1. The PoC start check needs a PoC start and runs in epoch 2.
- Expected: by the table below. The expectations are exact, so a verdict is set. A returned defect is `FAIL` and a defect issue.
- Done when: every check of the pack has a result.

| Group | Checks | Expected |
|---|---|---|
| Keys | a request with a wrong key; a request without a key | both are refused; a wrong key gets `401` |
| Bad client | broken JSON; a body over the limit; an unknown model; `max_tokens` over the limit; many connections with one key | a clear `4xx` answer and a log line; other requests are not affected |
| Client drops mid-stream | a client closes the connection in the middle of a stream | the gateway stops work on that request and logs the cancel; other requests are not affected |
| Hard prompts | prompts where hosts answer with one empty token or fail validation, 100 to 200 requests through the build and the baseline | the share of client refusals is compared with the baseline, without a threshold |
| Stalled request body | one request whose body stalls for 40 s, then 3 requests on the same connection and 20 on new ones | only the stalled request is refused; the refusal is in the log and in the HTTP response counter |
| PoC start | client answers in the 30 s before and after each PoC start | 0 `no escrow capacity` answers |
| Response cache | repeated requests with one key | cache hits, no errors |
| Accounting, release build only | gateway accounting against the chain after escrow rotation and settlement: nonce count, payouts, refund, by the [Economic Auditor](../economic-auditor) | the numbers are equal |

Each new confirmed defect adds a row.

### 5. Load against the baseline

- Checks: the build under the constant stand load, compared with the baseline build under the same load.
- Epochs: a preliminary build runs epoch 2, whole: one PoC and one confirmation PoC. A release build runs 6 to 12 epochs: at least 5 PoC and 5 confirmation PoC windows, across escrow rotation.
- Expected: no threshold. The comparison with the baseline is reported without a verdict. For a release build, memory per epoch is reported as growing or flat.
- Done when: the comparison is recorded. For a preliminary build this is the final result.

Compared per gateway and model, inside and outside PoC and confirmation PoC windows:

- client errors by type;
- p50, p95 and p99 latency;
- attempts per request and burned nonces;
- memory, CPU and restarts;
- empty host answers and how many reached the client.

What each host did and the quarantine events: [defect-hunting.md](defect-hunting.md), step 4.

### 6. Stress

- Checks: where errors and p95 grow, how the build refuses under overload, whether it recovers.
- Epochs: 1.
- Expected: no threshold. The request rate where errors grow is recorded and compared with the baseline.
- Done when: the failing rate is found and the recovery is recorded.

### 7. Operational checks

- Checks: a fault loses no request silently, service recovers by itself, and the build updates and rolls back as an operator would do it.
- Epochs: 2, under a constant small load.
- Expected: refusals are explicit; service recovers without manual action; accounting is not lost. For the update and the rollback two numbers are reported without a verdict: downtime and lost requests.
- Done when: each fault and each update has a record of what the client saw and how service recovered.

Faults, one after another: a gateway restart, a stop and return of one host of the group, a one-minute loss of the chain connection.

Update and rollback:

1. Record the image with its digest, the running config and the number of escrows.
2. Outside a PoC window, replace the image.
3. Wait for the first successful request. Measure the downtime and the lost requests from the generator results.
4. Run one epoch across a PoC.
5. Return the previous image the same way and take the same two measurements.
6. Check that the gateway serves requests and that the escrows of the new build do not block the old one.

## Thresholds

| What | Threshold | Source |
|---|---|---|
| Smoke and regression answers | the exact expectation of the check | this document, the defect issue |
| Client error share, p95, memory growth, update downtime | none | not set |

## Report

A preliminary build ends with a comment of tables and facts after step 5. A release build ends with a report on steps 1 to 7 and a recommendation.
