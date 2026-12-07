"""Write the host and task name of every change, failure and unreachable host, without results or diffs."""
import json
import os

from ansible.plugins.callback import CallbackBase

DOCUMENTATION = """
name: drift_summary
type: aggregate
short_description: changed, failed and unreachable tasks to the DRIFT_SUMMARY file
"""


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "drift_summary"
    CALLBACK_NEEDS_ENABLED = True

    def __init__(self):
        super().__init__()
        self.playbook = ""
        self.rows = []

    def v2_playbook_on_start(self, playbook):
        self.playbook = os.path.basename(playbook._file_name)

    def _add(self, result, status):
        row = {"host": result._host.get_name(), "playbook": self.playbook,
               "task": result._task.get_name(), "status": status}
        if row not in self.rows:
            self.rows.append(row)

    def v2_runner_on_ok(self, result):
        if result._result.get("changed"):
            self._add(result, "changed")

    def v2_runner_on_failed(self, result, ignore_errors=False):
        if not ignore_errors:
            self._add(result, "failed")

    def v2_runner_on_unreachable(self, result):
        self._add(result, "unreachable")

    def v2_playbook_on_stats(self, stats):
        with open(os.environ["DRIFT_SUMMARY"], "a", encoding="utf-8") as f:
            for row in self.rows:
                f.write(json.dumps(row) + "\n")
            f.write(json.dumps({"playbook": self.playbook, "done": True}) + "\n")
