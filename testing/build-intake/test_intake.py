import contextlib
import io
import json
import os
import tempfile
import unittest

import intake

REPO = "gonka-ai/gonka"
SHA = "a" * 40
OLD = "b" * 40
D1 = "sha256:" + "1" * 64
ZIP = "2" * 64
GOOD = f"""gateway protocol v6.1
Image: ghcr.io/gonka-ai/devshard-gateway:v6.1.0, digest `{D1}`.

## Changes
- fix the stall window (#2166)
- https://github.com/gonka-ai/gonka/pull/2170

CI: https://github.com/gonka-ai/gonka/actions/runs/77

## Install
See [the upgrade guide](https://github.com/gonka-ai/gonka/blob/main/docs/gateway.md).
"""


class FakeWeb:
    def __init__(self, body, assets=(), run="success", run_sha=SHA, tags=None, merged=(2166,), checks=(),
                 commits=("fix the stall window (#2166)", "pick the retry fix (#2200)"), side=f"{ZIP}  devshardd.zip\n"):
        self.body, self.assets, self.run, self.run_sha = body, list(assets), run, run_sha
        self.commits, self.side = [{"sha": f"{i:040x}", "commit": {"message": m}} for i, m in enumerate(commits)], side
        self.releases = [
            {"tag_name": "devshard/v6.1.0", "published_at": "2026-12-09T15:34:25Z"},
            {"tag_name": "devshard/v6.0.0", "published_at": "2026-11-02T09:10:17Z"},
            {"tag_name": "release/gateway/v6.0.4", "published_at": "2026-12-03T12:08:12Z"},
        ]
        self.tags = {"v6.1.0": D1} if tags is None else tags
        self.merged, self.checks = merged, list(checks)

    def api(self, path):
        base = f"/repos/{REPO}"
        if path == f"{base}/releases/tags/devshard/v6.1.0":
            return {
                "tag_name": "devshard/v6.1.0",
                "name": "Devshard Release v6.1.0",
                "html_url": "https://github.com/gonka-ai/gonka/releases/tag/devshard/v6.1.0",
                "published_at": "2026-12-09T15:34:25Z",
                "body": self.body,
                "assets": self.assets,
            }
        if path == f"{base}/commits/devshard/v6.1.0":
            return {"sha": SHA}
        if path.startswith(f"{base}/releases?"):
            page = int(dict(part.split("=") for part in path.partition("?")[2].split("&")).get("page", 1))
            return self.releases[100 * (page - 1) : 100 * page]
        if path.startswith(f"{base}/compare/devshard/v6.0.0...{SHA}"):
            query = dict(part.split("=") for part in path.partition("?")[2].split("&") if part)
            size, page = int(query.get("per_page", 250)), int(query.get("page", 1))
            if "page" not in query:
                size = min(size, 250)
            shown = self.commits[size * (page - 1) : size * page]
            return {"status": "ahead", "total_commits": len(self.commits), "commits": shown}
        if path.startswith(f"{base}/commits/{SHA}/check-runs"):
            return {"check_runs": self.checks}
        if path == f"{base}/actions/runs/77":
            return {"conclusion": self.run, "head_sha": self.run_sha}
        if path.startswith(f"{base}/pulls/"):
            n = int(path.rsplit("/", 1)[1])
            return {"merged_at": "2026-12-01T00:00:00Z", "merge_commit_sha": f"{n:040d}"} if n in self.merged else {}
        if path.startswith(f"{base}/compare/"):
            ancestor = path.split("/compare/")[1].split("...")[0]
            return {"status": "ahead" if ancestor in (f"{2166:040d}", OLD) else "diverged"}
        return None

    def text(self, url):
        return self.side

    def digest(self, image, ref):
        return self.tags.get(ref) or (ref if ref in self.tags.values() else None)


def statuses(web, features=None):
    report = intake.intake(web, REPO, "devshard/v6.1.0", features=features)
    return {row["item"]: row for row in report["items"]}, report


class Intake(unittest.TestCase):
    def test_a_build_that_came_with_everything(self):
        rows, report = statuses(FakeWeb(GOOD), features=[("2166", "stall window")])
        self.assertEqual({r["status"] for r in rows.values()}, {"PASS"})
        self.assertEqual(report["baseline"], "devshard/v6.0.0")
        self.assertEqual(report["commits_since_baseline"], 2)

    def test_a_bare_release_fails_each_item(self):
        rows, _ = statuses(FakeWeb("devshardd binary stamp v6.1.0\n"))
        self.assertEqual([r["status"] for r in rows.values()], ["FAIL"] * 5 + ["SKIP"])

    def test_a_protocol_version_of_one_number(self):
        rows, _ = statuses(FakeWeb("devshardd v6 protocol v6 binary stamp v6.0.0\n"))
        self.assertEqual(rows["Protocol version"]["found"], ["protocol 6"])

    def test_a_tag_without_its_digest_shows_the_registry_digest(self):
        rows, _ = statuses(FakeWeb(GOOD.replace(D1, "the digest")))
        self.assertEqual(rows["Digest"]["status"], "FAIL")
        self.assertIn(D1, rows["Digest"]["found"][0])

    def test_a_tag_or_pin_missing_from_the_registry(self):
        rows, _ = statuses(FakeWeb(GOOD, tags={}))
        self.assertIn("is not in the registry", rows["Digest"]["found"][0])
        pinned = FakeWeb(f"image ghcr.io/gonka-ai/devshard-gateway@{D1}\n", tags={})
        self.assertEqual(statuses(pinned)[0]["Digest"]["status"], "FAIL")
        pinned.tags = {"x": D1}
        self.assertEqual(statuses(pinned)[0]["Digest"]["status"], "PASS")

    def test_binary_checksums(self):
        zipped = {"name": "devshardd.zip", "digest": "sha256:" + ZIP, "browser_download_url": "u"}
        side = {"name": "devshardd.zip.sha256", "browser_download_url": "u"}
        self.assertEqual(statuses(FakeWeb(GOOD, [zipped, side]))[0]["Digest"]["status"], "PASS")
        self.assertEqual(statuses(FakeWeb(GOOD, [zipped]))[0]["Digest"]["status"], "FAIL")
        self.assertEqual(statuses(FakeWeb(GOOD + ZIP, [zipped]))[0]["Digest"]["status"], "PASS")
        wrong = dict(zipped, digest="sha256:" + "3" * 64)
        rows, _ = statuses(FakeWeb(GOOD, [wrong, side]))
        self.assertEqual(rows["Digest"]["status"], "FAIL")
        self.assertIn("GitHub gives", rows["Digest"]["found"][0])

    def test_a_checksum_in_the_release_for_a_binary_without_a_github_digest(self):
        bare = {"name": "devshardd.zip", "digest": None, "browser_download_url": "u"}
        rows, _ = statuses(FakeWeb(GOOD + f"`{ZIP.upper()}  devshardd.zip`\n", [bare]))
        self.assertEqual(rows["Digest"]["status"], "PASS")
        self.assertIn("GitHub gives no digest to compare", rows["Digest"]["found"][-1])
        self.assertEqual(statuses(FakeWeb(GOOD + f"other.zip {ZIP}\n", [bare]))[0]["Digest"]["status"], "FAIL")
        known = dict(bare, digest="sha256:" + "3" * 64)
        rows, _ = statuses(FakeWeb(GOOD + f"{ZIP}  devshardd.zip\n", [known]))
        self.assertEqual(rows["Digest"]["status"], "FAIL")
        self.assertIn(f"`devshardd.zip`: the release says `{ZIP}`, GitHub gives `{'3' * 64}`", rows["Digest"]["found"])

    def test_a_checksum_in_the_release_in_upper_case_or_of_another_file(self):
        zipped = {"name": "devshardd.zip", "digest": "sha256:" + "ab" * 32, "browser_download_url": "u"}
        rows, _ = statuses(FakeWeb(GOOD + f"SHA256 (devshardd.zip) = {'AB' * 32}.\n", [zipped]))
        self.assertEqual((rows["Digest"]["status"], rows["Digest"]["found"][-1]),
                         ("PASS", "`devshardd.zip` checksum is in the release"))
        bare = dict(zipped, digest=None)
        for line in (f"{ZIP}  devshardd.zip.asc", f"{ZIP}  old-devshardd.zip", f"{ZIP}  devshardd.zipx"):
            self.assertEqual(statuses(FakeWeb(GOOD + line + "\n", [bare]))[0]["Digest"]["status"], "FAIL", line)

    def test_a_checksum_file_without_a_checksum(self):
        zipped = {"name": "devshardd.zip", "digest": "sha256:" + ZIP, "browser_download_url": "u"}
        side = {"name": "devshardd.zip.sha256", "browser_download_url": "u"}
        for text in ("", " \n", "<html>Not Found</html>", ZIP[:40]):
            rows, _ = statuses(FakeWeb(GOOD, [zipped, side], side=text))
            self.assertEqual(rows["Digest"]["status"], "FAIL", text)
            self.assertIn("`devshardd.zip`: `devshardd.zip.sha256` holds no checksum", rows["Digest"]["found"])
        self.assertEqual(statuses(FakeWeb(GOOD, [zipped, side], side=ZIP.upper()))[0]["Digest"]["status"], "PASS")

    def test_a_ci_run_that_failed_or_ran_on_another_commit(self):
        self.assertEqual(statuses(FakeWeb(GOOD, run="failure"))[0]["Passing CI run"]["status"], "FAIL")
        rows, _ = statuses(FakeWeb(GOOD, run_sha=OLD))
        self.assertEqual(rows["Passing CI run"]["status"], "FAIL")
        self.assertIn("of commit `bbbbbbb`", rows["Passing CI run"]["found"][0])

    def test_failed_checks_of_the_commit_are_named(self):
        checks = [{"name": "Go Build and Test", "conclusion": "failure"}, {"name": "lint", "conclusion": "success"}]
        rows, _ = statuses(FakeWeb(GOOD, checks=checks))
        self.assertIn("1 passed, 1 failed (Go Build and Test)", rows["Passing CI run"]["found"][-1])

    def test_a_pull_command_is_not_install_instructions(self):
        body = GOOD.split("## Install")[0] + "```sh\ndocker pull ghcr.io/gonka-ai/devshard-gateway:v6.1.0\n```\n"
        self.assertEqual(statuses(FakeWeb(body))[0]["Install instructions"]["status"], "FAIL")

    def test_features_by_ancestry_by_message_and_missing(self):
        features = [("2166", "stall"), ("2200", "retry, cherry-picked"), ("2300", "not merged"), (OLD, "a commit")]
        rows, _ = statuses(FakeWeb(GOOD, merged=(2166, 2200, 2400)), features + [("2400", "merged elsewhere")])
        self.assertEqual(rows["Required features"]["status"], "FAIL")
        self.assertEqual(
            rows["Required features"]["found"],
            ["#2300 not merged: not merged", "#2400 merged elsewhere: merged, not in the build"],
        )

    def test_a_baseline_past_the_first_100_releases(self):
        web = FakeWeb(GOOD)
        newer = [{"tag_name": f"release/v0.3.{i}", "published_at": "2026-12-10T00:00:00Z"} for i in range(100)]
        web.releases = newer + web.releases
        self.assertEqual(statuses(web)[1]["baseline"], "devshard/v6.0.0")

    def test_a_cherry_pick_past_the_first_250_commits(self):
        commits = [f"change {i}" for i in range(310)]
        commits[280] = "pick the retry fix (#2200)"
        rows, report = statuses(FakeWeb(GOOD, merged=(2200,), commits=commits), [("2200", "retry, cherry-picked")])
        self.assertEqual(report["commits_since_baseline"], 310)
        self.assertEqual(rows["Required features"]["status"], "PASS")

    def test_the_command_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            listed = os.path.join(tmp, "features.tsv")
            with open(listed, "w", encoding="utf-8") as f:
                f.write("#2166\tstall window\n\n2300\n")
            self.assertEqual(intake.read_features(listed), [("2166", "stall window"), ("2300", "2300")])
            out, real = io.StringIO(), intake.Web
            intake.Web = lambda token=None: FakeWeb(GOOD)
            try:
                with contextlib.redirect_stdout(out):
                    code = intake.main(["devshard/v6.1.0", "--json", os.path.join(tmp, "r.json")])
            finally:
                intake.Web = real
            self.assertEqual(code, 0)
            self.assertIn("| Required features | `SKIP` | no feature list given |", out.getvalue())
            with open(os.path.join(tmp, "r.json"), encoding="utf-8") as f:
                self.assertEqual(json.load(f)["commit"], SHA)


if __name__ == "__main__":
    unittest.main()
