# Build intake

Step 1 of the [gateway methodology](../methodology/gateway.md): what a DevShard or gateway build came with, read before its test starts. Python 3.10+, standard library only. It reads the release of the tag on GitHub, the commit behind it and the image registry, and touches no host.

| Item | `PASS` when | Shown besides |
|---|---|---|
| Digest | every image tag the release names has its registry digest written in the release, every digest pin exists in the registry, and every binary has a `.sha256` file or its checksum in the release | the digest the registry gives |
| Protocol version | the release says `protocol v<number>` | |
| List of changes | the release names pull requests, has a change section or a compare link | commits since the baseline build |
| Passing CI run | the release links a workflow run that succeeded on the commit of the tag | passed and failed checks of that commit, the failed ones by name |
| Install instructions | the release has a section or a link named install, upgrade, setup, deploy, rollout, migration or runbook | |
| Required features | every listed pull request or commit is in the build | the missing ones |

An item the build did not come with is `FAIL`. A `docker pull` line is not install instructions. Required features are `SKIP` without a list. A pull request is in the build when its merge commit is an ancestor of the tag, or a commit since the baseline names its number, which covers a cherry-pick. The baseline is the previous release of the same tag family, such as `devshard/`.

## Run

```bash
python3 testing/build-intake/intake.py devshard/v6.1.0 --features features.tsv --json intake.json > intake.md
```

`--features` is a TSV of pull request number or commit, then a name; the list comes from the release guide of the version. `--baseline` sets another baseline tag, `--repo` another repository. `GITHUB_TOKEN` raises the GitHub rate limit and is sent to `api.github.com` only. Exit code: 0 with no `FAIL`, 1 with one, 2 when a read failed.

## Self-test

```bash
python3 -m unittest discover -s testing/build-intake -p 'test_*.py'
```
