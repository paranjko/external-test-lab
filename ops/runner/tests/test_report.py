import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
import notify
import report

PLAYBOOKS = ["host-prep.yml", "harden.yml"]
PUBLIC = {"host": "host-a", "playbook": "host-prep.yml", "task": "host_prep : Kernel settings", "status": "changed"}
PRIVATE = {"host": "host-b", "playbook": "harden.yml", "task": "harden : SSH settings in force", "status": "failed"}
DOWN = {"host": "host-c", "playbook": "harden.yml", "task": "harden : SSH settings on disk", "status": "unreachable"}


class Report(unittest.TestCase):
    def run_report(self, *rows):
        """Return the public texts, the job outputs and the exit code."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp).resolve()
            items = list(rows) + [{"playbook": p, "done": True} for p in PLAYBOOKS]
            (tmp / "summary.jsonl").write_text("".join(json.dumps(i) + "\n" for i in items))
            env = {"GITHUB_OUTPUT": f"{tmp}/output", "GITHUB_STEP_SUMMARY": f"{tmp}/public",
                   "GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "o/r",
                   "GITHUB_RUN_ID": "1", "GITHUB_SHA": "0" * 40}
            posted = []

            def api(method, path, body=None):
                if method == "GET":
                    return []
                posted.append(json.dumps(body))
                return {"number": 7}

            code = 0
            with mock.patch.dict(os.environ, env), mock.patch.object(report, "api", api), \
                    mock.patch.object(sys, "argv", ["report.py", f"{tmp}/summary.jsonl", *PLAYBOOKS]):
                try:
                    report.main()
                except SystemExit as e:
                    code = e.code
            outputs = dict(line.split("=", 1) for line in (tmp / "output").read_text().splitlines())
            if "runner_log" in outputs:
                self.assertEqual(outputs["runner_log"], f"{tmp}/harden.log")
            return posted, (tmp / "public").read_text() + str(code), outputs, code

    def test_no_difference(self):
        posted, _, outputs, code = self.run_report()
        self.assertEqual((posted, outputs, code), ([], {"drift": "no"}, 0))

    def test_private_difference_opens_no_issue(self):
        posted, public, outputs, code = self.run_report(PRIVATE)
        self.assertEqual(posted, [])
        self.assertEqual(outputs["drift"], "yes")
        self.assertIn("runner_log", outputs)
        self.assertTrue(code)
        for word in ("host-b", "harden", "SSH"):
            self.assertNotIn(word, public)

    def test_both_differences_list_only_the_public_one(self):
        posted, public, outputs, _ = self.run_report(PUBLIC, PRIVATE)
        self.assertIn("runner_log", outputs)
        for text in (*posted, public):
            self.assertNotIn("host-b", text)
            self.assertNotIn("harden", text)
        self.assertIn("found 1 task results", posted[0])
        self.assertIn("host-a", posted[0])

    def test_unreachable_host_is_public(self):
        posted, _, outputs, _ = self.run_report(DOWN)
        self.assertIn("host-c", posted[0])
        self.assertNotIn("runner_log", outputs)


class Notify(unittest.TestCase):
    ENV = {"RESULT": "failure", "DRIFT": "yes", "RUN_URL": "https://run", "RUNNER_LOG": "/var/lib/drift/x/harden.log"}

    def test_message_names_the_log(self):
        self.assertIn("/var/lib/drift/x/harden.log", notify.message(self.ENV))
        self.assertNotIn("node15", notify.message({**self.ENV, "RUNNER_LOG": ""}))

    def test_public_log_does_not_repeat_the_message(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.ENV, clear=True), contextlib.redirect_stdout(out):
            notify.main()
        self.assertNotIn("harden.log", out.getvalue())


if __name__ == "__main__":
    unittest.main()
