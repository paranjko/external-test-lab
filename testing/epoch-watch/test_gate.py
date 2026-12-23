import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gate  # noqa: E402

METRICS = b"""# HELP x
process_resident_memory_bytes 1.048576e+08
devshard_gateway_limit_rejections_total{model="Model/A",reason="queue_depth"} 7
"""


def run(command, db="/nonexistent"):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = gate.main(["gateway-v6", db], command)
    return rc, out.getvalue()


class Gate(unittest.TestCase):
    def test_other_commands_are_refused(self):
        with mock.patch.object(gate, "get") as get, mock.patch.object(gate, "docker") as docker:
            for command in ("", "id", "ledger; id", "ledger\nid", "events", "events 1 2", "events ../1", "health x",
                            "participants 5\n", "settings 5"):
                self.assertEqual(run(command), (1, ""), command)
            get.assert_not_called()
            docker.assert_not_called()

    def test_ledger_is_dumped_and_not_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "accounting.db")
            with contextlib.closing(sqlite3.connect(db)) as c:
                c.execute("create table t (a)")
                c.execute("insert into t values ('x''y')")
                c.commit()
            before = sorted(os.listdir(tmp)), os.stat(db).st_mtime_ns
            rc, dump = run("ledger", db)
            self.assertEqual((sorted(os.listdir(tmp)), os.stat(db).st_mtime_ns), before)
        self.assertEqual(rc, 0)
        with contextlib.closing(sqlite3.connect(":memory:")) as c:
            c.executescript(dump)
            self.assertEqual(c.execute("select a from t").fetchall(), [("x'y",)])

    def test_a_missing_ledger_is_not_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(sqlite3.OperationalError):
                run("ledger", os.path.join(tmp, "accounting.db"))
            self.assertEqual(os.listdir(tmp), [])

    def test_stats_of_an_epoch(self):
        with mock.patch.object(gate, "get", return_value=b'{"events": []}') as get:
            rc, out = run("events 692")
        self.assertEqual((rc, json.loads(out)), (0, {"events": []}))
        get.assert_called_once_with("http://127.0.0.1:19146/api/v1/epochs/692/events")

    def test_health_line_is_the_one_the_analyzers_read(self):
        def docker(*args):
            if args[0] == "stats":
                return "391.3MiB / 121.5GiB"
            return "image@sha256:aa sha256:bb" if "Image" in args[2] else "0 2026-12-04T08:40:50.2Z running"

        with mock.patch.object(gate, "get", return_value=METRICS), mock.patch.object(gate, "docker", docker):
            _, out = run("health")
        line = "2026-12-23T14:00:00Z health gdc-node0 " + out
        for name in ("economic-auditor", "build-compare"):
            sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", name))
        import compare
        import ea
        m = ea.HEALTH.match(line)
        self.assertEqual((m["host"], m["started"], m["ref"], m["id"]),
                         ("gdc-node0", "2026-12-04T08:40:50.2Z", "image@sha256:aa", "sha256:bb"))
        m = compare.HEALTH.match(line)
        self.assertEqual((m["rss"], m["rej"].strip()), ("100", "model=Model/A,reason=queue_depth 7"))


if __name__ == "__main__":
    unittest.main()
