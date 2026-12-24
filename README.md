# External Test Lab & Community DevNet

Community-owned testing function for the [Gonka](https://github.com/gonka-ai/gonka) network: protocol upgrades, DevShards, inference flows, host/broker operations, and geographically distributed network behavior — validated before governance decisions and production rollout.

This repository hosts the public artifacts of the 4-month pilot approved by Gonka governance.

## Key links

| | |
|---|---|
| Proposal discussion | [gonka-ai/gonka#1388](https://github.com/gonka-ai/gonka/discussions/1388) |
| Governance proposal | [#82 — passed 2026-07-10](https://gonka.gg/network/proposals/82) |
| Escrow contract (funds) | [`gonka1g57f45qjvn0529vpgj8x8mzt8r5k4audchm3pp9pezywxwf4rexqlj8ayw`](https://gonka.gg/address/gonka1g57f45qjvn0529vpgj8x8mzt8r5k4audchm3pp9pezywxwf4rexqlj8ayw) |
| Escrow source & verification | [paranjko/testlab-devnet-escrow](https://github.com/paranjko/testlab-devnet-escrow) |
| Issue tracker | [Issues](../../issues) — defects, validation requests, DevNet access |
| Task board | [Gonka External Test Lab](https://github.com/users/paranjko/projects/1) — planned, active, and completed work |
| DevNet status & dashboards | [gonka-dev.net](https://gonka-dev.net) · [grafana.gonka-dev.net](https://grafana.gonka-dev.net/d/gdc-network/gonka-devnet-network?orgId=1&from=now-24h&to=now&timezone=utc) |
| Security reports | See [SECURITY.md](SECURITY.md) — **do not open public issues for vulnerabilities** |

## What is being built

| Component | Purpose |
|---|---|
| **Community DevNet** | Small always-on geographically distributed network for protocol, node, DevShard, and operational testing. Hosts connecting their own nodes are welcome. |
| **Burst GPU testing** | Temporary rental of large GPU capacity for release-candidate, model-compatibility, and load tests. Usage itemized in monthly reports. |
| **External Testing Team** | Two QA / infrastructure testing engineers validating pre-release builds, DevShards, and deliverables from external teams. See the [role archive](jobs/). |

## Broker OpenAI compatibility

[![skills.sh](https://skills.sh/b/paranjko/external-test-lab)](https://skills.sh/paranjko/external-test-lab)

Specs for each broker's OpenAI HTTP proxy, before the inference gateway.
Two independent skills (folder names match YAML `name`):

| | |
|---|---|
| Chat Completions host-compat | [`skills/openai-host-compat/`](skills/openai-host-compat/) |
| Responses adapter (`POST /v1/responses`) | [`skills/openai-responses-adapter/`](skills/openai-responses-adapter/) |

Install (one or both; not `--all` as the default):

```bash
npx skills add paranjko/external-test-lab --skill openai-host-compat
npx skills add paranjko/external-test-lab --skill openai-responses-adapter
```

Human catalog pointers: [`broker-compat/`](broker-compat/).

## Broker gateway operations

| | |
|---|---|
| DevShard gateway 4.1.1 — standalone setup guide (fresh slot, settings, mint, smoke, cutover, public accounting link) | [`broker-ops/v411-gateway-setup-guide.md`](broker-ops/v411-gateway-setup-guide.md) |

## Experimental incident tooling

[`gonkactl-trace/`](https://github.com/paranjko/external-test-lab/tree/59cf1961170b678be1b76527de3c071994f0f46c/gonkactl-trace) collects read-only evidence and
builds offline HTML incident reports, with optional Perfetto and OTLP exports.
The draft includes a synthetic example and states its interpretation limits;
it is separate from the operator CLI and test qualification harness.

## Team

| Role | Owner |
|---|---|
| Project Lead | [Sergii Paranko](https://www.linkedin.com/in/paranko/) ([@paranjko](https://github.com/paranjko)) |
| Infrastructure Lead | [Mikhail Chudinov](https://www.linkedin.com/in/mikhail-chudinov/) (Mitch) |
| QA Engineers | 2 hired (2nd started Sep 7) — posting kept in [jobs/](jobs/) |

## Repository roadmap

Artifacts appear in this repository as the pilot milestones deliver them, per the approved proposal. Status is updated in place.

| Milestone | Artifact | Location | Status |
|---|---|---|---|
| M1 | DevNet architecture note | [`devnet/architecture.md`](devnet/architecture.md) | published |
| M1 | QA hiring | [`jobs/`](jobs/) | filled — 1 engineer |
| M1 | Initial test strategy | [`testing/archive/test-strategy.md`](testing/archive/test-strategy.md) | published |
| M1 | Node deployment runbook | [`net-deployment-runbook/`](https://github.com/paranjko/external-test-lab/tree/7faf606885f2079ea1f588529c3416ae62540b3f/net-deployment-runbook) | published — `1.0.0-alpha.0` |
| M1→M2 | Monthly public report #1 | [`reports/monthly/2026-08-month-1.md`](reports/monthly/2026-08-month-1.md) | published |
| M2 | Monthly public report #2 | [`reports/monthly/2026-09-month-2.md`](reports/monthly/2026-09-month-2.md) | published |
| M2 | Join guide, regional layout | [`net-deployment-runbook/ROLE-JOIN.md`](https://github.com/paranjko/external-test-lab/blob/7faf606885f2079ea1f588529c3416ae62540b3f/net-deployment-runbook/ROLE-JOIN.md), [`devnet/regions.md`](devnet/regions.md) | published |
| M2 | Smoke & regression checklists, live task board | [`testing/archive/smoke-checklist.md`](testing/archive/smoke-checklist.md), [`testing/archive/regression-checklist.md`](testing/archive/regression-checklist.md), [task board](https://github.com/users/paranjko/projects/1) | published — task board **live** |
| M2 | Broker OpenAI host-compat + Responses adapter | [`broker-compat/`](broker-compat/) | published |
| M2 | DevShard gateway 4.1.1 broker setup guide | [`broker-ops/`](broker-ops/) | published |
| M2→M3 | External Host JOIN and recovery | [`net-deployment-runbook/ROLE-JOIN.md`](https://github.com/paranjko/external-test-lab/blob/7faf606885f2079ea1f588529c3416ae62540b3f/net-deployment-runbook/ROLE-JOIN.md) | JOIN, backup and restore verified for tested flows; further validation continues |
| M3 | Monthly public report #3 | [`reports/monthly/2026-10-month-3.md`](reports/monthly/2026-10-month-3.md) | published |
| M3 | Test automation scripts (smoke-level) | [`testing/gonka-check/`](testing/gonka-check/), [`testing/archive/e2e.md`](testing/archive/e2e.md) | published — scheduled execution in progress |
| M3 | Incident log, participant onboarding guide | [`net-deployment-runbook/RECOVER-INCIDENT.md`](https://github.com/paranjko/external-test-lab/blob/7faf606885f2079ea1f588529c3416ae62540b3f/net-deployment-runbook/RECOVER-INCIDENT.md), [`ROLE-JOIN.md`](https://github.com/paranjko/external-test-lab/blob/7faf606885f2079ea1f588529c3416ae62540b3f/net-deployment-runbook/ROLE-JOIN.md) | recovery and onboarding guides published; incident-log consolidation in progress |
| M4 | Monthly public report #4 | [`reports/monthly/2026-11-month-4.md`](reports/monthly/2026-11-month-4.md) | published |
| M4 | Final reports, lessons learned, handoff package | `reports/`, `docs/` | planned |

Folders are created together with their first real artifact — an absent folder means the milestone that delivers it has not been reached yet.

## Reporting and transparency

- Monthly public reports cover deliverables, incidents, spending by budget line, remaining balance, and next-month plan. Reports are posted here and linked in [discussion #1388](https://github.com/gonka-ai/gonka/discussions/1388).
- Release-readiness and DevShard validation reports are published when testable artifacts are provided per the handoff requirements in the proposal.
- Security-sensitive findings follow the private disclosure process in [SECURITY.md](SECURITY.md).
- Unused funds at the end of the pilot are returned to the Community Pool, per the proposal and the escrow contract terms.

## Ownership and handoff

This repository is community-owned by intent. It is planned to be transferred to the `gonka-ai` organization (or another community-designated home) as part of the pilot handoff. Owner model, emergency access, and handoff procedure will be documented in `docs/handoff.md` during the pilot.

## License

[Apache-2.0](LICENSE) applies **only to Test Lab artifacts** in this repository (plans, runbooks, reports, scripts, and other materials authored by the pilot).

It does **not** apply to Gonka network software, protocol code, or chain state. This repository contains no Gonka source code. The Gonka network and its codebase are licensed under separate [terms](https://github.com/gonka-ai/gonka/blob/main/LICENSE.md).
