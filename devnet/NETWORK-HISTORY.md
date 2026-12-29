# Community DevNet network history

Every change to the running network: proposals, upgrades, hosts added or retired. One line per change, newest last.

## Genesis

| Chain ID | Genesis SHA-256 | Genesis time |
|---|---|---|
| `gonka-devnet-community` | `7c76efc5…8262e` ([genesis](genesis/7c76efc566f094fad5b221f331596673a206d79af79e5325cec6b40a9f78262e/)) | 2026-10-20 12:06 UTC |

Earlier histories with the same chain ID are not recorded here.

## Changes

| Date (UTC) | Change | Why / link |
|---|---|---|
| 2026-10-20 | Proposal 1: update approved DevShard versions | run v6 from the [lab build](https://github.com/paranjko/external-test-lab/releases/tag/lab-gonka-pr-1792-67230e4dcc0a) of gonka-ai/gonka#1792 |
| 2026-10-20 | Proposal 2: restore genesis guardian host roles and source PoC model field | carry the previous network's values over, [proposal 2](https://node0.gonka-dev.net/chain-api/cosmos/gov/v1/proposals/2) |
| 2026-10-21 | Proposal 3: replace DevShard escrow creator allowlist | only the three stand gateway accounts open escrows, [proposal 3](https://node0.gonka-dev.net/chain-api/cosmos/gov/v1/proposals/3) |
| 2026-10-23 | Proposal 4: update approved DevShard versions | v6 to the official `v6.0.0-rc1` build for the load tests, #282 |
| 2026-10-23 | Proposal 6: raise the DevShard nonce limit to match Mainnet (proposal 5 rejected) | load tests, #282 |
| 2026-10-26 | Proposal 8: disable confirmation PoC (proposal 7 rejected) | load tests, #282 |
| 2026-10-27 | Validators 10 → 5: node3, node5, node6 and node9 become ML nodes of node0, node8, node2 and node10; node7 retired; Qwen3-0.6B removed | not recorded |
| 2026-10-27 | Proposal 9: disable Guardian fallback for DevNet model groups | not recorded, [proposal 9](https://node0.gonka-dev.net/chain-api/cosmos/gov/v1/proposals/9) |
| 2026-10-27 | Proposal 10: four expected confirmation PoCs per epoch | not recorded, [proposal 10](https://node0.gonka-dev.net/chain-api/cosmos/gov/v1/proposals/10) |
| 2026-10-28 | Proposal 11: pause confirmation PoC | not recorded, [proposal 11](https://node0.gonka-dev.net/chain-api/cosmos/gov/v1/proposals/11) |
| 2026-10-28 | Proposal 12: epoch length 15391 blocks | not recorded, [proposal 12](https://node0.gonka-dev.net/chain-api/cosmos/gov/v1/proposals/12) |
| 2026-10-28 | Proposal 13: four confirmation PoCs on the long epoch | not recorded, [proposal 13](https://node0.gonka-dev.net/chain-api/cosmos/gov/v1/proposals/13) |
| 2026-11-02 | node14 replaces node4 as the ops host: monitoring, faucet, public site | node4 kept dropping off at its provider |
| 2026-11-02 | Proposal 14: epoch length 1311 blocks | #299 |
| 2026-11-03 | Proposal 15: approve DevShard v6.0.0 for v6 | #300 |
| 2026-11-03 | DevShard wrapper on every host to v6.0.0 | #298 |
| 2026-11-04 | node12 joins as a Qwen3-4B validator; node11 keeps only 7B | #295 |
| 2026-11-04 | node13 replaces node6 as the ML node of node2; node15 becomes the load host | #302 |
| 2026-11-05 | Proposal 16: restore confirmation PoC | back after the epoch change, #299 |
| 2026-11-05 | Proposal 17: one genesis guardian per model | PoC tie-breaks need a guardian per model after proposal 9, [proposal 17](https://node0.gonka-dev.net/chain-api/cosmos/gov/v1/proposals/17) |
| 2026-11-09 | Proposal 18: genesis guardians move to single-node participants | #308 |
| 2026-11-13 | Proposals 19, 20: delegation `v_min` 0 for one epoch, then back to 2 | #322 |
| 2026-11-14 | node9 runs as a Qwen3-4B validator | #323 |
| 2026-11-16 | node10 retired | #324 |
| 2026-11-18 | MLNode image `4.0.0-sigma3` on all nine ML nodes | #329 |
| 2026-11-19 | Proposal 21: register Qwen3-8B and move the 7B target weight share to it; Qwen2.5-7B stays registered | #336 |
| 2026-11-19 | Qwen3-8B replaces Qwen2.5-7B on all five ML nodes that served it | DevNet needs a model with reasoning output, as on Mainnet, #336 |
| 2026-11-19 | Proposals 22, 23: delegation `v_min` 0 for one epoch, then back to 2 | the Qwen3-8B group had no confirmed weight and could not become eligible, #336 |
| 2026-11-19 | Proposal 24: `v_min` 0, confirmation PoC paused | with both on, a group of new members never gets confirmed weight, #336 |
| 2026-11-20 | Proposal 25: Qwen3-8B becomes the initial delegation model | no hosts were left on Qwen2.5-7B and total weight shrank every epoch, #336 |
| 2026-11-20 | Proposal 26: register Qwen3-4B-Thinking-2507 and move the Qwen3-4B-Instruct-2507 target weight share to it | #344 |
| 2026-11-20 | Qwen3-4B-Thinking-2507 replaces Qwen3-4B-Instruct-2507 on all four ML nodes that served it | to check the gateway functions for reasoning models, #344 |
| 2026-11-20 | Proposal 27: `v_min` back to 2, confirmation PoC restored | both new model groups hold confirmed weight, #336 |
| 2026-11-21 | Proposal 28: `v_min` 0, confirmation PoC paused | the Qwen3-4B-Thinking-2507 group lost its weight when one of its hosts lost its network at PoC, #345 |
| 2026-11-21 | Proposal 29: node2 becomes a PoC guardian | the only guardian that checks Qwen3-4B-Thinking-2507 was offline, #346 |
| 2026-12-01 | ML proxy nginx to 1.30.8 | #352 |
| 2026-12-01 | Proposal 30: replace the node0 gateway escrow creator | the gateway account was replaced, [proposal 30](https://node0.gonka-dev.net/chain-api/cosmos/gov/v1/proposals/30) |
| 2026-12-02 | node9 and node12 published over https behind Caddy | same setup as the other validators, #358 |
| 2026-12-02 | node16 joins as a Qwen3-8B validator | #360 |
| 2026-12-03 | node3 moves from the ML nodes of node0 to a Qwen3-8B validator of its own | node0 restarted vLLM on node3 when health checks over the network timed out, #364 |
| 2026-12-06 | node17 replaces node16 as a Qwen3-8B validator | the GPU of node16 failed during PoC, #367 |
| 2026-12-09 | Proposal 31: approve DevShard `v6.1.0-rc3` for v6.1, remove v4.1 and v4.2 | v6.1 test; the old versions had no requests, #382 |
| 2026-12-10 | Proposal 32: confirmation PoC on | gateway test through confirmation PoC, #391 |
| 2026-12-12 | Proposal 33: confirmation PoC off | gateway load steps, #396 |
| 2026-12-15 | Proposal 34: confirmation PoC on | v0.2.17 upgrade test, #405 |
| 2026-12-15 | Proposal 35: chain and API to v0.2.17 at height 882178 | ahead of the Mainnet upgrade, #405 |
| 2026-12-16 | MLNode image `4.0.0-sigma5` on all ten ML nodes | the image of the v0.2.17 upgrade, #408 |
| 2026-12-25 | node5 moves from the ML nodes of node8 to a Qwen3-8B validator of its own | splits the voting share of node8, #437 |
| 2026-12-28 | Caddy to 2.11.9 on node3, node9 and node17, after node12 on 2026-12-27 | 2.11.7 kept a broken connection open, #440 |
| 2026-12-28 | node9 takes requests over http on port 8000, without Caddy | the standard install; tests DevShard over HTTP/2, #441 |
| 2026-12-28 | Proposal 36: regular and confirmation PoC move from prefill to decode | as proposed on Mainnet, #445 |
