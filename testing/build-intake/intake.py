#!/usr/bin/env python3
"""Build intake: what a build came with, read from its release before the test starts.

Reads the release of a tag, the commit it points at and the image registry. See README.md.
"""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"
IMAGE = re.compile(r"\b(ghcr\.io/[\w.-]+(?:/[\w.-]+)+)(?::([\w][\w.-]*))?(?:@(sha256:[0-9a-f]{64}))?")
PROTOCOL = re.compile(r"\bprotocol\s+v?(\d+(?:\.\d+)*)\b", re.I)
RUN = r"github\.com/{repo}/actions/runs/(\d+)"
PULL = r"(?:github\.com/{repo}/pull/|(?<![\w/])#)(\d+)\b"
CHANGES = re.compile(r"(?im)^#{1,6}\s.*\b(what'?s changed|changes|changelog|fixes)\b|/compare/\S+\.\.\.\S+")
HOWTO = r"install|upgrade|set ?up|deploy|rollout|migrat|runbook|how to run"
INSTALL = re.compile(rf"(?im)^#{{1,6}}\s.*\b(?:{HOWTO}).*$|\[[^\]]*\b(?:{HOWTO})[^\]]*\]\(\S+\)|https?://\S*(?:{HOWTO})\S*")
MANIFESTS = ", ".join(
    f"application/vnd.{kind}+json"
    for kind in (
        "oci.image.index.v1",
        "docker.distribution.manifest.list.v2",
        "oci.image.manifest.v1",
        "docker.distribution.manifest.v2",
    )
)
ITEMS = ("Digest", "Protocol version", "List of changes", "Passing CI run", "Install instructions", "Required features")


class Web:
    """The three reads the checks need. Tests replace it."""

    def __init__(self, token=None):
        self.token = token
        self.registry = {}

    def _open(self, url, headers, method="GET"):
        req = urllib.request.Request(url, headers=headers, method=method)
        return urllib.request.urlopen(req, timeout=30)

    def api(self, path):
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "build-intake"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            with self._open(API + path, headers) as f:
                return json.load(f)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise

    def text(self, url):
        with self._open(url, {"User-Agent": "build-intake"}) as f:
            return f.read(4096).decode("utf-8", "replace")

    def digest(self, image, ref):
        """The digest the registry gives for a tag or a digest of ghcr.io/<image>, or None."""
        name = image.removeprefix("ghcr.io/")
        if name not in self.registry:
            with self._open(f"https://ghcr.io/token?scope=repository:{name}:pull", {}) as f:
                self.registry[name] = json.load(f).get("token", "")
        headers = {"Authorization": f"Bearer {self.registry[name]}", "Accept": MANIFESTS}
        try:
            with self._open(f"https://ghcr.io/v2/{name}/manifests/{ref}", headers, "HEAD") as f:
                return f.headers.get("Docker-Content-Digest")
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404):
                return None
            raise


def quote(ref):
    return urllib.parse.quote(ref, safe="/")


def family(tag):
    return tag.rsplit("/", 1)[0] if "/" in tag else ""


def previous(releases, release):
    """The release of the same tag family published just before this one."""
    older = [
        r
        for r in releases
        if family(r["tag_name"]) == family(release["tag_name"])
        and (r.get("published_at") or "") < (release.get("published_at") or "")
    ]
    return max(older, key=lambda r: r["published_at"])["tag_name"] if older else None


def releases(web, repo):
    out, page = [], 1
    while True:
        got = web.api(f"/repos/{repo}/releases?per_page=100&page={page}") or []
        out += got
        if len(got) < 100:
            return out
        page += 1


def contains(web, repo, ancestor, sha):
    cmp = web.api(f"/repos/{repo}/compare/{quote(ancestor)}...{sha}")
    return bool(cmp) and cmp.get("status") in ("ahead", "identical")


def stated(body, name):
    """The SHA-256 the release body gives on a line that names the file."""
    named = re.compile(rf"(?<![\w.-]){re.escape(name)}(?![\w-]|\.\w)")
    for line in body.splitlines():
        found = re.search(r"\b[0-9a-fA-F]{64}\b", line) if named.search(line) else None
        if found:
            return found[0].lower()
    return None


def check_digest(web, body, assets):
    found, missing = [], []
    for image, tag, pin in sorted(set(IMAGE.findall(body))):
        if pin:
            there = web.digest(image, pin)
            (found if there else missing).append(f"`{image}@{pin}`" + ("" if there else " is not in the registry"))
            continue
        if not tag:
            continue
        real = web.digest(image, tag)
        if not real:
            missing.append(f"`{image}:{tag}` is not in the registry")
        elif real in body:
            found.append(f"`{image}:{tag}` is `{real}`, as the release says")
        else:
            missing.append(f"`{image}:{tag}` has no digest in the release; the registry gives `{real}`")
    names = {a["name"] for a in assets}
    for asset in assets:
        name = asset["name"]
        if name.endswith(".sha256"):
            continue
        real = (asset.get("digest") or "").removeprefix("sha256:").lower()
        if f"{name}.sha256" in names:
            side = next(a for a in assets if a["name"] == f"{name}.sha256")
            said = (web.text(side["browser_download_url"]).split() or [""])[0].lower()
            if not re.fullmatch(r"[0-9a-f]{64}", said):
                missing.append(f"`{name}`: `{name}.sha256` holds no checksum")
            elif real and said != real:
                missing.append(f"`{name}`: `{name}.sha256` says `{said}`, GitHub gives `{real}`")
            else:
                found.append(f"`{name}` has `{name}.sha256`")
        elif real and (real in body.lower() or stated(body, name) == real):
            found.append(f"`{name}` checksum is in the release")
        elif stated(body, name) and not real:
            found.append(f"`{name}` checksum is in the release; GitHub gives no digest to compare")
        elif stated(body, name):
            missing.append(f"`{name}`: the release says `{stated(body, name)}`, GitHub gives `{real}`")
        else:
            missing.append(f"`{name}` has no checksum in the release" + (f"; GitHub gives `{real}`" if real else ""))
    if not found and not missing:
        return "FAIL", ["the release names no image and has no binary"]
    return ("FAIL" if missing else "PASS"), missing + found


def check_protocol(body):
    versions = sorted(set(PROTOCOL.findall(body)))
    return ("PASS", ["protocol " + ", ".join(versions)]) if versions else ("FAIL", ["the release names no protocol version"])


def check_changes(repo, body, total, baseline):
    since = f"{total} commit{'' if total == 1 else 's'} since `{baseline}`" if baseline and total is not None else None
    pulls = sorted({int(n) for n in re.findall(PULL.format(repo=re.escape(repo)), body)})
    if pulls or CHANGES.search(body):
        what = f"{len(pulls)} pull requests named" if pulls else "a change section"
        return "PASS", [what + (f"; {since}" if since else "")]
    return "FAIL", ["the release lists no changes" + (f"; {since}" if since else "")]


def check_ci(web, repo, body, sha):
    runs = sorted(set(re.findall(RUN.format(repo=re.escape(repo)), body)))
    checks = (web.api(f"/repos/{repo}/commits/{sha}/check-runs?per_page=100") or {}).get("check_runs", [])
    failed = sorted({c["name"] for c in checks if c.get("conclusion") in ("failure", "timed_out", "cancelled")})
    passed = sum(1 for c in checks if c.get("conclusion") == "success")
    seen = f"checks of the commit: {passed} passed, {len(failed)} failed" + (f" ({', '.join(failed)})" if failed else "")
    if not checks:
        seen = "the commit has no checks"
    if not runs:
        return "FAIL", ["the release links no CI run", seen]
    out, status = [], "PASS"
    for run_id in runs:
        run = web.api(f"/repos/{repo}/actions/runs/{run_id}") or {}
        ok = run.get("conclusion") == "success" and run.get("head_sha") == sha
        if not ok:
            status = "FAIL"
        other = "" if run.get("head_sha") == sha else f", of commit `{(run.get('head_sha') or 'unknown')[:7]}`"
        out.append(f"run {run_id}: {run.get('conclusion') or 'not found'}{other}")
    return status, out + [seen]


def check_install(body):
    hits = [body[body.rfind("\n", 0, m.start()) + 1 : m.end()].strip()[:90] for m in INSTALL.finditer(body)]
    if hits:
        return "PASS", [f"`{hits[0]}`" + (f" and {len(hits) - 1} more" if len(hits) > 1 else "")]
    return "FAIL", ["the release has no install section or link"]


def read_features(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                ref, _, name = line.partition("\t")
                rows.append((ref.strip().lstrip("#"), name.strip() or ref.strip()))
    return rows


def check_features(web, repo, features, sha, commits):
    if features is None:
        return "SKIP", ["no feature list given"]
    out, status = [], "PASS"
    for ref, name in features:
        if ref.isdigit():
            pull = web.api(f"/repos/{repo}/pulls/{ref}") or {}
            merge = pull.get("merge_commit_sha") if pull.get("merged_at") else None
            by_message = next((c for c in commits if re.search(rf"#{ref}\b", c["message"])), None)
            if merge and contains(web, repo, merge, sha):
                continue
            if by_message:
                continue
            status = "FAIL"
            out.append(f"#{ref} {name}: " + ("merged, not in the build" if merge else "not merged"))
        elif not contains(web, repo, ref, sha):
            status = "FAIL"
            out.append(f"`{ref[:7]}` {name}: not in the build")
    return status, out or [f"all {len(features)} are in the build"]


def since(web, repo, baseline, sha):
    """An unpaged comparison stops at 250 commits."""
    total, commits, page = None, [], 1
    while True:
        cmp = web.api(f"/repos/{repo}/compare/{quote(baseline)}...{sha}?per_page=100&page={page}") or {}
        if page == 1:
            total = cmp.get("total_commits")
        got = [{"sha": c["sha"], "message": c["commit"]["message"]} for c in cmp.get("commits", [])]
        commits += got
        if not got or len(commits) >= (total or 0):
            return total, commits
        page += 1


def intake(web, repo, tag, baseline=None, features=None):
    release = web.api(f"/repos/{repo}/releases/tags/{quote(tag)}")
    if not release:
        raise SystemExit(f"no release for tag {tag} in {repo}")
    commit = web.api(f"/repos/{repo}/commits/{quote(tag)}")
    if not commit:
        raise SystemExit(f"tag {tag} points at no commit in {repo}")
    sha, body = commit["sha"], release.get("body") or ""
    baseline = baseline or previous(releases(web, repo), release)
    total, commits = since(web, repo, baseline, sha) if baseline else (None, [])
    results = [
        check_digest(web, body, release.get("assets") or []),
        check_protocol(body),
        check_changes(repo, body, total, baseline),
        check_ci(web, repo, body, sha),
        check_install(body),
        check_features(web, repo, features, sha, commits),
    ]
    return {
        "repo": repo,
        "tag": tag,
        "name": release.get("name") or tag,
        "url": release.get("html_url"),
        "published": release.get("published_at"),
        "commit": sha,
        "baseline": baseline,
        "commits_since_baseline": total,
        "items": [{"item": item, "status": status, "found": found} for item, (status, found) in zip(ITEMS, results)],
    }


def render(report):
    lines = [
        f"# Build intake: {report['tag']}",
        "",
        f"[{report['name']}]({report['url']}), published {report['published']}, commit `{report['commit'][:7]}`"
        + (f", baseline `{report['baseline']}`" if report["baseline"] else ", no baseline"),
        "",
        "| Item | Status | Found |",
        "|---|---|---|",
    ]
    for row in report["items"]:
        lines.append(f"| {row['item']} | `{row['status']}` | {'; '.join(row['found']).replace('|', '/')} |")
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("tag", help="release tag of the build, such as devshard/v6.1.0")
    ap.add_argument("--repo", default="gonka-ai/gonka")
    ap.add_argument("--baseline", help="tag of the baseline build; default: the previous release of the same family")
    ap.add_argument("--features", help="TSV of the features the version needs: pull request number or commit, name")
    ap.add_argument("--json", help="write the report as JSON here")
    args = ap.parse_args(argv)
    features = read_features(args.features) if args.features else None
    web = Web(os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"))
    try:
        report = intake(web, args.repo, args.tag, args.baseline, features)
    except (urllib.error.URLError, TimeoutError) as e:
        print(f"read failed: {e}", file=sys.stderr)
        return 2
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
    sys.stdout.write(render(report))
    return 1 if any(row["status"] == "FAIL" for row in report["items"]) else 0


if __name__ == "__main__":
    sys.exit(main())
