# Testing

The test methodology in force is in [methodology](methodology). The other folders hold tools, load scenarios and data.

| Folder | What it is for | Used in the methodology |
|---|---|---|
| [archive](archive) | The first documents, M1 to M3, not in force: test strategy, smoke and regression checklists, `gonka-check` guide | not mentioned |
| [baseline](baseline) | Load in fixed rate steps through a gateway, samplers of vLLM and DevShard, summary tables, results | [defect hunting](methodology/defect-hunting.md), steps 2 and 3 |
| [build-compare](build-compare) | Two samples of one stand in one report | [defect hunting](methodology/defect-hunting.md), step 6 |
| [build-intake](build-intake) | What a gateway or DevShard build came with, read before its test | [gateway](methodology/gateway.md), step 1 |
| [devshard-stuck-connection](devshard-stuck-connection) | Go test: DevShard opens a new connection to a host when the old one only refuses | not mentioned |
| [devshard-v6-load](devshard-v6-load) | Load scenarios for a live stand and for local mocks, the constant stand load | [gateway](methodology/gateway.md), steps 5 to 7; [DevShard](methodology/devshard.md), step 6; [defect hunting](methodology/defect-hunting.md), step 2 |
| [devshard-v6-restart](devshard-v6-restart) | Go test: a host keeps its slots of an open escrow after a restart | not mentioned |
| [dishonest-host](dishonest-host) | Proxy that spoils the answers of one host by scenario | [defect hunting](methodology/defect-hunting.md), step 3 |
| [economic-auditor](economic-auditor) | Gateway accounting per escrow against its settlement on chain | [defect hunting](methodology/defect-hunting.md), step 5; [gateway](methodology/gateway.md), step 4 |
| [epoch-watch](epoch-watch) | Collection and analysis of every epoch without a manual start | [defect hunting](methodology/defect-hunting.md), steps 2, 4 and 5 |
| [escrow-slots](escrow-slots) | Chain snapshot of mainnet epoch 409, input of `gcheck escrow` | not mentioned |
| [gateway-accounting](gateway-accounting) | Accounting ledger of each gateway, saved once per epoch | [defect hunting](methodology/defect-hunting.md), step 2 |
| [gateway-regression](gateway-regression) | Smoke and regression checks of a deployed gateway, also run in CI | [gateway](methodology/gateway.md), steps 2 and 4; [DevShard](methodology/devshard.md), step 2; [defect hunting](methodology/defect-hunting.md), step 3 |
| [gateway-v6-load](gateway-v6-load) | Local load on mocks: `kovec/gateway:v6` against the v6.0.0-rc1 gateway | not mentioned |
| [gonka-check](gonka-check) | `gcheck`: smoke and chain checks of DevNet, readiness watch, escrow slot study | not mentioned |
| [host-behavior-analyzer](host-behavior-analyzer) | What the client got and what each host did, per epoch | [defect hunting](methodology/defect-hunting.md), step 4; [gateway](methodology/gateway.md), step 5; [DevShard](methodology/devshard.md), step 6 |
| [methodology](methodology) | Checks of a gateway build and a DevShard version, defect hunting | the methodology itself |
