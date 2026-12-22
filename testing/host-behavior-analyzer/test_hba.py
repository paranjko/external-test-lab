import contextlib
import gzip
import io
import json
import os
import tempfile
import unittest

import hba

M = "Model/A"
WINDOWS = """window\tstart_utc\tend_utc\textra
10-PoC\t2026-01-01T00:00:00Z\t2026-01-01T00:05:00Z\tx
10-cPoC/0\t2026-01-01T00:30:00Z\t2026-01-01T00:35:00Z\tx
11-PoC\t2026-01-01T01:00:00Z\t2026-01-01T01:05:00Z\tx
"""
TO = "2026-01-01T02:00:00Z"


def line(t, msg, **kw):
    return json.dumps({"time": f"2026-01-01T{t}Z", "level": "INFO", "msg": msg, **kw})


def attempt(t, req, host, terminal, **kw):
    return line(t, "attempt finished", request=req, host=host, terminal=terminal, **kw)


def finished(t, req, outcome, **kw):
    return line(t, "request finished", request=req, model=M, outcome=outcome, **kw)


LOG = [
    "not json",
    attempt("00:10:00.1", "r1", "hostAAAA", "won", first_token_ms=100, max_gap_ms=40),
    finished("00:10:00.5", "r1", "served"),
    attempt("00:11:00", "r2", "hostBBBB", "empty_stream", first_token_ms=0, max_gap_ms=0),
    attempt("00:11:01", "r2", "hostAAAA", "won", first_token_ms=300, max_gap_ms=90),
    finished("00:11:02", "r2", "served"),
    attempt("00:02:00", "r3", "hostBBBB", "empty_stream"),
    attempt("00:02:01", "r3", "hostCCCC", "empty_stream"),
    finished("00:02:02", "r3", "failed_before_first_byte", error="empty content stream"),
    finished("00:31:00", "r4", "failed_before_first_byte", error="no escrow capacity"),
    attempt("00:20:00", "r5", "hostAAAA", "won", first_token_ms=50),
    line("00:12:00.000", "host withheld from routing", host="hostBBBB", model=M, reason="consecutive_failures",
         ejection_count=1, consecutive_failures=5, failure_rate=0.5, failure_volume=6.0, withheld_for_ms=30000),
    line("00:12:31", "host back in routing", host="hostBBBB", model=M, ejection_count=1),
    line("00:40:00", "host withheld from routing", host="hostCCCC", model=M, reason="failure_rate",
         ejection_count=2, consecutive_failures=0, failure_rate=0.10, failure_volume=25.0, withheld_for_ms=60000),
    line("00:50:00", "host cut off after transport faults", host="hostAAAA", model=M,
         reason="consecutive_transport_faults", backoff_count=1, cut_off_for_ms=5600),
    line("00:50:06", "host back after its cut-off", host="hostAAAA", model=M, backoff_count=1),
    line("01:10:00", "host cut off after transport faults", host="hostAAAA", model=M,
         reason="half_open_probe_failed", backoff_count=2, cut_off_for_ms=9000),
    line("01:10:05", "host back after its cut-off", host="hostAAAA", model=M, backoff_count=2),
    line("01:20:00", "host cut off after transport faults", host="hostAAAA", model=M,
         reason="consecutive_transport_faults", backoff_count=3, cut_off_for_ms=20000),
    line("01:30:00", "host withheld from routing", host="hostCCCC", model=M, reason="consecutive_failures",
         ejection_count=1, consecutive_failures=6, failure_rate=1.0, failure_volume=6.0, withheld_for_ms=30000),
    attempt("01:30:05", "r8", "hostCCCC", "won", attempt_ms=2000),
    finished("01:30:06", "r8", "served"),
    line("01:30:10.249990", "host back in routing", host="hostCCCC", model=M, ejection_count=1),
    line("01:30:10.250", "host stats reset at epoch", epoch=11, pairs=3, withheld=1, cut_off=0),
    attempt("03:00:00", "r9", "hostAAAA", "won"),
]


def participants(epoch, updated, misses):
    return {"schema_version": 10, "epoch_index": epoch, "participants": [
        {"participant": "gonka1xyzhostAAAA", "model": M, "updated_at": updated, "assigned_nonces": 100,
         "protocol_misses": misses, "protocol_invalid": 1, "timeouts_applied": 0}]}


def client(n, target, sent_at, **kw):
    return json.dumps({"n": n, "target": target, "model": M, "sent_at": f"2026-01-01T{sent_at}Z", **kw})


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.windows = os.path.join(d, "windows.tsv")
        with open(self.windows, "w") as fh:
            fh.write(WINDOWS)
        self.log = os.path.join(d, "gateway.log.gz")
        with gzip.open(self.log, "wt") as fh:
            fh.write("\n".join(LOG) + "\n")
        for name, doc in (("p-e10-a.json", participants(10, "2026-01-01T01:00:00Z", 1)),
                          ("p-e10-b.json", participants(10, "2026-01-01T01:30:00Z", 2)),
                          ("p-e11.json", participants(11, "2026-01-01T02:30:00Z", 4)),
                          ("p-e9.json", participants(9, "2026-01-01T00:00:00Z", 7))):
            with open(os.path.join(d, name), "w") as fh:
                json.dump(doc, fh)
        rows = [client(1, "gw-a.example", "00:10:00", status=200, first_token_s=0.5, total_s=4.0),
                client(2, "gw-a.example", "00:10:01", status=200, first_token_s=1.5, total_s=6.0),
                client(3, "gw-a.example", "00:10:02", status=503, error="http_503",
                       detail='{"error":{"message":"no escrow capacity"}}\n', total_s=0.4),
                client(4, "gw-b.example", "00:10:03", status=200, first_token_s=9.0, total_s=9.0)]
        for name in ("requests-1.jsonl", "requests-2.jsonl"):
            with open(os.path.join(d, name), "w") as fh:
                fh.write("\n".join(rows) + "\n\n")
        self.dir = d

    def tearDown(self):
        self.tmp.cleanup()

    def analysis(self, settings=None):
        a = hba.Analysis(hba.Calendar(hba.load_windows(self.windows), TO), settings)
        a.read_gateway_log(self.log)
        a.read_participants(hba.expand([os.path.join(self.dir, "p-*.json")]))
        a.read_client(hba.expand([os.path.join(self.dir, "requests-*.jsonl")]), "gw-a")
        return a


class CalendarTest(Fixture):
    def test_epochs_start_at_poc_and_windows_split_them(self):
        cal = hba.Calendar(hba.load_windows(self.windows), TO)
        self.assertEqual(cal.epochs, [(10, "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z"),
                                      (11, "2026-01-01T01:00:00Z", TO)])
        self.assertEqual(cal.place("2026-01-01T00:04:59Z"), (10, "PoC"))
        self.assertEqual(cal.place("2026-01-01T00:05:00Z"), (10, "outside"))
        self.assertEqual(cal.place("2026-01-01T00:30:00Z"), (10, "cPoC"))
        self.assertEqual(cal.place("2026-01-01T01:59:59Z"), (11, "outside"))
        self.assertIsNone(cal.place("2025-12-31T23:59:59Z"))
        self.assertIsNone(cal.place(TO))


class RequestsTest(Fixture):
    def test_attempts_per_request_by_window(self):
        rows = {(r["model"], r["epoch"], r["window"]): r for r in self.analysis().request_rows()}
        out = rows[(M, 10, "outside")]
        self.assertEqual((out["requests"], out["outcomes"]), (2, {"served": 2}))
        self.assertEqual((out["attempts_per_request"], out["more_than_one_attempt"]), (1.5, 1))
        poc = rows[(M, 10, "PoC")]
        self.assertEqual((poc["requests"], poc["attempts_per_request"]), (1, 2.0))
        cpoc = rows[(M, 10, "cPoC")]
        self.assertEqual((cpoc["requests"], cpoc["requests_with_attempts"]), (1, 0))
        self.assertEqual(rows[("unknown", 10, "outside")]["requests_with_attempts"], 1)

    def test_by_run_sums_epochs(self):
        rows = {(r["model"], r["window"]): r for r in self.analysis().request_rows(by_run=True)}
        self.assertEqual(rows[(M, "outside")]["epoch"], "all")
        self.assertEqual(rows[(M, "outside")]["requests"], 3)


class HostsTest(Fixture):
    def test_outcomes_first_token_pause_and_failures_to_client(self):
        rows = {(r["host"], r["model"], r["epoch"], r["window"]): r for r in self.analysis().host_rows()}
        a = rows[("hostAAAA", M, 10, "outside")]
        self.assertEqual((a["attempts"], a["outcomes"]), (2, {"won": 2}))
        self.assertEqual((a["first_token_p50_ms"], a["first_token_p95_ms"], a["longest_pause_ms"]), (100, 300, 90))
        self.assertEqual(rows[("hostCCCC", M, 10, "PoC")]["failures_to_client"], 1)
        self.assertEqual(rows[("hostBBBB", M, 10, "PoC")]["failures_to_client"], 0)
        self.assertEqual(rows[("hostAAAA", "unknown", 10, "outside")]["attempts"], 1)
        self.assertNotIn(("hostAAAA", M, 11, "outside"), rows)

    def test_the_last_attempt_is_found_by_time_not_by_text(self):
        path = os.path.join(self.dir, "precision.log")
        with open(path, "w") as fh:
            fh.write("\n".join([attempt("00:20:00", "r7", "hostAAAA", "transport_error"),
                                attempt("00:20:00.5", "r7", "hostBBBB", "empty_stream"),
                                finished("00:20:01", "r7", "failed_before_first_byte",
                                         error="every attempt failed")]) + "\n")
        a = hba.Analysis(hba.Calendar(hba.load_windows(self.windows), TO))
        a.read_gateway_log(path)
        rows = {r["host"]: r["failures_to_client"] for r in a.host_rows()}
        self.assertEqual(rows, {"hostAAAA": 0, "hostBBBB": 1})

    def test_an_attempt_keeps_the_model_of_a_request_that_finished_after_the_run(self):
        path = os.path.join(self.dir, "late.log")
        with open(path, "w") as fh:
            fh.write("\n".join([attempt("01:59:59", "r20", "hostAAAA", "won"),
                                finished("02:00:01", "r20", "served")]) + "\n")
        a = hba.Analysis(hba.Calendar(hba.load_windows(self.windows), TO))
        a.read_gateway_log(path)
        self.assertEqual([(r["host"], r["model"], r["epoch"]) for r in a.host_rows()], [("hostAAAA", M, 11)])
        (row,) = a.request_rows()
        self.assertEqual((row["model"], row["requests"], row["requests_with_attempts"]), (M, 0, 1))

    def test_an_unreadable_snapshot_is_skipped(self):
        broken = os.path.join(self.dir, "p-e10-c.json")
        open(broken, "w").close()
        a = self.analysis()
        self.assertEqual(a.skipped, [broken])
        self.assertEqual([(r["epoch"], r["misses"]) for r in a.protocol_rows()], [(10, 2), (11, 4)])

    def test_misses_from_the_latest_snapshot_inside_the_run(self):
        rows = self.analysis().protocol_rows()
        self.assertEqual([(r["epoch"], r["misses"], r["invalid"]) for r in rows], [(10, 2, 1), (11, 4, 1)])
        self.assertEqual(self.analysis().protocol_rows(by_run=True)[0]["misses"], 6)


class QuarantineTest(Fixture):
    def statuses(self, settings):
        return [(r["mechanism"], r["status"], r["note"]) for r in self.analysis(settings).quarantine_rows()]

    def test_without_settings_every_event_is_skip_with_a_note_on_the_defaults(self):
        rows = self.statuses(None)
        self.assertEqual([s for _, s, _ in rows], ["SKIP"] * 6)
        self.assertEqual(rows[0][2], "settings not captured; follows the defaults")
        self.assertIn("rate 0.100 < 0.15", rows[1][2])
        self.assertEqual(rows[2][2], "settings not captured; follows the defaults")
        self.assertIn("back before the end", rows[3][2])
        self.assertIn("cut off 20000 ms, rule 12800 ms plus up to 20 %", rows[4][2])

    def test_with_settings_pass_and_fail(self):
        self.assertEqual([s for _, s, _ in self.statuses({})], ["PASS", "FAIL", "PASS", "FAIL", "FAIL", "PASS"])

    def test_settings_per_model_change_the_verdict(self):
        settings = {"perf_failure_rate_threshold": 0.5, "models": {M: {"perf_failure_rate_threshold": 0.05}}}
        self.assertEqual(self.statuses(settings)[1][1], "PASS")
        self.assertEqual(self.statuses({"perf_ejection_base_seconds": 20})[0][1], "FAIL")

    def test_a_cut_off_takes_the_cap_only_when_its_count_reaches_it(self):
        s = hba.settings_for({}, M)
        ev = {"time": "2026-01-01T00:50:00Z", "reason": "consecutive_transport_faults"}
        for count, hold, ok in ((1, 5600, True), (1, 60000, False), (6, 55000, True), (6, 60000, True),
                                (6, 72000, True), (5, 60000, False), (7, 60000, True)):
            problems = hba.check_event("cut-off", dict(ev, backoff_count=count), hold, None, None, s)
            self.assertEqual(problems == [], ok, (count, hold, problems))

    def test_cut_off_bounds_follow_the_logged_milliseconds(self):
        s = hba.settings_for({}, M)
        ev = {"time": "2026-01-01T00:50:00Z", "reason": "consecutive_transport_faults"}
        for count, hold, ok in ((3, 12800, True), (4, 20480, True), (6, 52428, True), (3, 12799, False),
                                (3, 15360, True), (3, 15361, False)):
            problems = hba.check_event("cut-off", dict(ev, backoff_count=count), hold, None, None, s)
            self.assertEqual(problems == [], ok, (count, hold, problems))

    def test_end_duration_and_return(self):
        r = self.analysis().quarantine_rows()[0]
        self.assertEqual((r["host"], r["epoch"], r["window"], r["reason"], r["count"]),
                         ("hostBBBB", 10, "outside", "consecutive_failures", 1))
        self.assertEqual((r["start"], r["end"], r["duration_s"], r["back"]),
                         ("2026-01-01T00:12:00.000Z", "2026-01-01T00:12:30.000Z", 30.0, "2026-01-01T00:12:31.000Z"))


    def test_the_epoch_reset_ends_a_hold_early(self):
        r = self.analysis({}).quarantine_rows()[-1]
        self.assertEqual((r["end"], r["duration_s"], r["back"], r["status"], r["note"]),
                         ("2026-01-01T01:30:10.250Z", 10.25, "2026-01-01T01:30:10.249Z", "PASS",
                          "ended by the epoch reset"))


    def test_an_ejection_under_the_pool_cap_is_not_applied(self):
        rows = self.analysis().quarantine_rows()
        self.assertEqual([(r["mechanism"], r["hosts_of_model"], r["applied"]) for r in rows[:3]],
                         [("ejection", 3, "no: the pool cap leaves all 3 hosts in routing"),
                          ("ejection", 3, "no: the pool cap leaves all 3 hosts in routing"),
                          ("cut-off", 3, "yes")])
        settings = {"perf_max_ejection_fraction": 1, "perf_min_available_hosts": 0}
        rows = self.analysis(settings).quarantine_rows()
        self.assertEqual((rows[0]["sent_during"], rows[0]["applied"]), (0, "yes"))
        self.assertEqual((rows[-1]["hosts_of_model"], rows[-1]["sent_during"], rows[-1]["applied"]),
                         (1, 1, "no: attempts sent during the hold"))


class ClientTest(Fixture):
    def test_dedupe_target_share_percentiles_and_refusals(self):
        (r,) = self.analysis().client_rows()
        self.assertEqual((r["gateway"], r["epoch"], r["window"], r["sent"], r["completed"]),
                         ("gw-a.example", 10, "outside", 3, 2))
        self.assertEqual((r["first_token_p50_s"], r["first_token_p95_s"], r["total_p95_s"]), (0.5, 1.5, 6.0))
        self.assertEqual(r["refusals"], {"http_503: no escrow capacity": 1})


class LogTest(unittest.TestCase):
    def test_a_truncated_gzip_is_read_up_to_the_cut(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "cut.log.gz")
            body = "\n".join(line(f"00:10:{i:02d}", "noise", pad="x" * 400) for i in range(60)) + "\n"
            data = gzip.compress(body.encode())
            with open(path, "wb") as fh:
                fh.write(data[: len(data) - 20])
            stats = {"lines": 0, "truncated": False}
            n = sum(1 for _ in hba.read_log(path, stats))
            self.assertTrue(stats["truncated"])
            self.assertEqual(stats["lines"], n)
            self.assertGreater(n, 0)


class CliTest(Fixture):
    def test_markdown_and_json(self):
        out = io.StringIO()
        js = os.path.join(self.dir, "out.json")
        with contextlib.redirect_stdout(out):
            code = hba.main(["--log", self.log, "--windows", self.windows, "--to", TO, "--client",
                             os.path.join(self.dir, "requests-*.jsonl"), "--target", "gw-a", "--participants",
                             os.path.join(self.dir, "p-*.json"), "--by", "run", "--json", js])
        self.assertEqual(code, 0)
        text = out.getvalue()
        for header in ("## Client", "## Requests", "## Hosts", "## Hosts per epoch", "## Quarantine"):
            self.assertIn(header, text)
        with open(js) as fh:
            doc = json.load(fh)
        self.assertEqual(sorted(doc), ["client", "epochs", "hosts", "hosts_per_epoch", "log", "quarantine",
                                       "requests", "skipped_snapshots"])
        self.assertEqual(doc["epochs"][-1][2], TO)
        self.assertEqual([e[0] for e in doc["epochs"]], sorted(e[0] for e in doc["epochs"]))
        self.assertEqual({r["epoch"] for r in doc["hosts"]}, {"all"})


if __name__ == "__main__":
    unittest.main()
