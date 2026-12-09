# Network bootstraps

Each network has two reviewed files in this directory:
`<chain_id>.json` is the descriptor and `<chain_id>.env` is its deterministic
endpoint projection. The descriptor schema is
[`schema/v1.bootstrap.schema.json`](../schema/v1.bootstrap.schema.json).
Examples are kept in subdirectories.

The optional [software contract](SOFTWARE.md) pins the installation inputs.
The DevNet descriptor includes the
[`v2026.10.06` profile](https://github.com/paranjko/external-test-lab/blob/7faf606885f2079ea1f588529c3416ae62540b3f/net-deployment-runbook/profiles/releases/v2026.10.06.lock).

Change a pair in a PR and keep the filename equal to `chain_id`.
No secret, credential or private key belongs in these files.
This repository no longer publishes them.
