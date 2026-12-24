"""Report the drift summary in the job summary and in one open issue; exit 1 on drift."""
import json
import os
import sys
import urllib.request

TITLE = "Hosts differ from the repository"
PRIVATE = {"harden.yml"}  # its differences stay in the log on the runner


def api(method, path, body=None):
    req = urllib.request.Request(
        f"{os.environ['GITHUB_API_URL']}/repos/{os.environ['GITHUB_REPOSITORY']}{path}",
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                 "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def open_issue():
    page = 1
    while True:
        issues = api("GET", f"/issues?state=open&per_page=100&page={page}")
        for issue in issues:
            if issue["title"] == TITLE and "pull_request" not in issue:
                return issue["number"]
        if len(issues) < 100:
            return None
        page += 1


def output(**values):
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.writelines(f"{k}={v}\n" for k, v in values.items())


def main():
    path, playbooks = sys.argv[1], set(sys.argv[2:])
    rows, done = [], set()
    with open(path, encoding="utf-8") as f:
        for line in f:
            item = json.loads(line)
            if item.get("done"):
                done.add(item["playbook"])
            else:
                rows.append(item)
    if done != playbooks:
        sys.exit(f"no result from {', '.join(sorted(playbooks - done))}")

    private = [r for r in rows if r["playbook"] in PRIVATE and r["status"] != "unreachable"]
    rows = [r for r in rows if r not in private]
    if private:
        output(runner_log=os.path.join(os.path.dirname(os.path.abspath(path)), "harden.log"))

    run = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    if not rows and private:
        text = "The differences are in the log on the runner."
    elif not rows:
        text = f"No difference on {len(playbooks)} playbooks."
    else:
        lines = ["| Host | Playbook | Task | Status |", "|---|---|---|---|"]
        lines += [f"| {r['host']} | {r['playbook']} | {r['task']} | {r['status']} |"
                  for r in sorted(rows, key=lambda r: (r["host"], r["playbook"]))]
        text = (f"Check mode on `{os.environ['GITHUB_SHA'][:7]}` ([run]({run})) found "
                f"{len(rows)} task results that differ from the repository.\n\n" + "\n".join(lines))
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
        f.write(text + "\n")
    if not rows:
        output(drift="yes" if private else "no")
        sys.exit(text if private else 0)

    number = open_issue()
    if number:
        api("POST", f"/issues/{number}/comments", {"body": text})
    else:
        number = api("POST", "/issues", {"title": TITLE, "body": text, "labels": ["workstream:ops"]})["number"]
    output(drift="yes", issue=f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/issues/{number}")
    sys.exit(f"drift reported in issue #{number}")


if __name__ == "__main__":
    main()
