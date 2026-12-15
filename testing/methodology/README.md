# Test methodology for Community DevNet

Three methodologies in one form:

- [gateway.md](gateway.md): a new gateway build.
- [devshard.md](devshard.md): a new DevShard version.
- [defect-hunting.md](defect-hunting.md): what the client view hides: host outcomes, money, a bad client and a dishonest host. It runs inside the load steps of the other two and on its own.

A gateway build can ship more often than a DevShard version. Each DevShard version ships with a stable gateway release, and the two are checked together.

## Scope

The Lab checks gateway builds and DevShard versions on DevNet. The chain itself is not under test. Unit tests, integration tests and local tests on mocks stay with the developers. A build or a candidate comes with a link to the passing CI run of its last commit.

## Form of a step

Every step has the same fields:

| Field | Content |
|---|---|
| Checks | the risk the step covers |
| Epochs | the duration in stand epochs |
| Expected | the normal result; a threshold names its source |
| Done when | the condition to move to the next step |

The summary table of each methodology names the tool of every step: a script or checklist of this repository, or how the step is done by hand.

## Baseline

The baseline is the set of measurements of the previous build or version: latency, throughput, client error share and memory. A new build or version is compared with it.

- It is taken on the same stand, under the same load. For a gateway build the previous build runs beside the new one in the same minutes.
- It is taken two ways: through the gateway, and directly to DevShard without the gateway.
- The results of each version are kept in [reports](../../reports): the summary tables, the scenario and settings of the run, and the checksums of the raw archives. The raw logs and archives stay with the Lab.

A result without a baseline is described, not compared.

## Rules

- A verdict needs a threshold with a source. A result without a threshold is reported against the baseline, without `PASS` or `FAIL`.
- Durations are counted in stand epochs. A load step covers whole PoC and confirmation PoC windows. The windows are read from the chain.
- A confirmed defect gets its own issue. The retest result goes into that issue.
- The check stops when the build does not start or the smoke fails.

## Test issue

Each new gateway build or DevShard version gets one issue: what is checked, its kind, and the list of steps from the methodology. Each step is a sub-issue. The result of a step is a comment in its sub-issue, by the fields of the step.
