"""Self-test of the charge report: a made-up log, ledger dumps and run file."""
import contextlib, gzip, io, json, os, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import charges  # noqa: E402

SCHEMA = """CREATE TABLE accounting_costs (escrow_id TEXT, nonce INTEGER, reserved INTEGER, actual INTEGER,
 input_length INTEGER, max_tokens INTEGER, input INTEGER, output INTEGER, status INTEGER);
CREATE TABLE accounting_nonces (escrow_id TEXT, nonce INTEGER, sent INTEGER, acknowledged INTEGER, usage TEXT,
 timeout_kind TEXT, timeout_action TEXT, timeout_reason TEXT, terminal TEXT, phase TEXT);
"""
KEY, DAY = "0a1b2c3d", "2026-12-21T10:00:"


def cost(escrow, nonce, reserved, actual, output, usage="winner", terminal="won", status=2):
    return (f"INSERT INTO accounting_costs VALUES('{escrow}',{nonce},{reserved},{actual},400,256,100,{output},{status});\n"
            f"INSERT INTO accounting_nonces VALUES('{escrow}',{nonce},1,1,'{usage}','','','','{terminal}','normal');\n")


def line(sec, msg, rid, **fields):
    return "gateway  | " + json.dumps({"time": f"{DAY}{sec:02d}.5Z", "msg": msg, "request": rid, **fields}) + "\n"


def finished(sec, rid, outcome, key=KEY, **fields):
    return line(sec, "request finished", rid, api_key_id=key, model="m/one", outcome=outcome, **fields)


LOG = (
    line(1, "request refused", "g0", api_key_id="none", status=401, reason="access_denied")
    + line(2, "nonce committed", "g1", escrow="100", nonce=5) + line(2, "nonce committed", "g1", escrow="100", nonce=6)
    + line(3, "attempt finished", "g1", escrow="100", nonce=6, terminal="won")
    + finished(4, "g1", "failed_mid_stream", error="context canceled")
    + line(6, "nonce committed", "g2", escrow="100", nonce=7) + finished(7, "g2", "served")
    + finished(11, "g3", "failed_before_first_byte", error="no escrow capacity")
    + line(12, "gateway limiter turned a request away", "g4", api_key_id=KEY, status=429, reason="queue_depth")
    + line(12, "request body not received: connection closed", "g9", api_key_id=KEY, status=400, error="i/o timeout")
    + line(13, "nonce committed", "g5", escrow="200", nonce=1) + finished(14, "g5", "served", key="another")
    + line(20, "nonce committed", "g6", escrow="100", nonce=9) + finished(21, "g6", "served")
    + line(31, "nonce committed", "g8", escrow="100", nonce=11)
    + finished(45, "g8", "failed_mid_stream", error="context canceled")
    + finished(50, "g7", "served")
    + "not a log line\n"
)
DUMP = SCHEMA + cost("100", 5, 800, 0, 0, "loser", "lost") + cost("100", 6, 900, 310, 40) + cost("100", 7, 700, 650, 16)


def sent(group, sec, end, answer_id=None, request="r", seconds=1.0):
    return {"group": group, "request": request, "model": "m/one", "stream": True, "sent": f"{DAY}{sec:06.3f}Z",
            "seconds": seconds, "status": 200 if answer_id else 503, "end": end, "id": answer_id}


RUN = [sent("stream-drop", 2, "dropped", "devshard-100-6", "run-drop"), sent("stream-drop", 6, "answered", "devshard-100-7"),
       sent("bad-client", 10, "refused"), sent("bad-client", 12, "refused"),
       sent("slow-reader", 19, "answered", "devshard-100-9", "run-slow-0", 2.0),
       sent("poc-drop", 30, "dropped", "devshard-100-11", "run-pocdrop-0")]


def report(run=RUN, dumps=(DUMP,), log=LOG, **kw):
    with tempfile.TemporaryDirectory() as tmp:
        path, paths = os.path.join(tmp, "gateway.log.gz"), []
        with gzip.open(path, "wt") as f:
            f.write(log)
        for i, text in enumerate(dumps):
            paths.append(os.path.join(tmp, f"dump{i}.sql"))
            with open(paths[-1], "w") as f:
                f.write(text)
        requests, nonces = charges.read_log([path])
        return charges.charges(requests, nonces, charges.read_dumps(paths), run, **kw)


def outcomes(doc):
    return {(r["group"], r["outcome"]): r for r in doc["outcomes"]}


class Charges(unittest.TestCase):
    def test_a_dropped_stream_is_charged_for_its_nonces(self):
        doc = report()
        self.assertEqual(doc["key_id"], KEY)
        row = outcomes(doc)[("stream-drop", "failed_mid_stream: context canceled")]
        self.assertEqual({k: row[k] for k in ("requests", "nonces", "in_ledger", "reserved", "charged", "output")},
                         {"requests": 1, "nonces": 2, "in_ledger": 2, "reserved": 1700, "charged": 310, "output": 40})
        drop = doc["streams"][0]
        self.assertEqual((drop["request"], drop["end"], drop["nonces"], drop["charged"]),
                         ("run-drop", "dropped", ["100-5", "100-6"], 310))
        self.assertEqual(drop["ledger"], "loser lost status 2; winner won status 2")

    def test_refusals_get_the_group_of_their_time_and_no_charge(self):
        got = outcomes(report())
        for outcome in ("failed_before_first_byte: no escrow capacity", "limiter 429: queue_depth",
                        "body not received 400: connection closed"):
            row = got[("bad-client", outcome)]
            self.assertEqual((row["requests"], row["nonces"], row["charged"]), (1, 0, 0), outcome)

    def test_a_refusal_right_after_a_group_change_goes_to_the_new_group(self):
        run = [sent("smoke", 6, "answered", "devshard-100-7", seconds=5.2), sent("bad-client", 11.3, "refused")]
        got = outcomes(report(run))
        self.assertIn(("bad-client", "failed_before_first_byte: no escrow capacity"), got)
        self.assertEqual({g for g, _ in got}, {"smoke", "bad-client"})

    def test_other_keys_and_other_times_are_left_out(self):
        doc = report()
        self.assertEqual(sum(r["requests"] for r in doc["outcomes"]), 7)

    def test_a_drop_the_gateway_logged_late_keeps_its_group(self):
        doc = report()
        self.assertEqual(outcomes(doc)[("poc-drop", "failed_mid_stream: context canceled")]["requests"], 1)
        self.assertEqual([s["request"] for s in doc["streams"]], ["run-drop", "run-slow-0", "run-pocdrop-0"])
        self.assertNotIn("refused 401: access_denied", {r["outcome"] for r in doc["outcomes"]})

    def test_a_nonce_missing_from_the_ledger_is_counted_as_missing(self):
        doc = report()
        row = outcomes(doc)[("slow-reader", "served")]
        self.assertEqual((row["nonces"], row["in_ledger"], row["charged"]), (1, 0, 0))
        slow = doc["streams"][1]
        self.assertEqual((slow["group"], slow["end"], slow["in_ledger"], slow["ledger"]), ("slow-reader", "answered", 0, ""))

    def test_a_later_dump_replaces_an_earlier_one(self):
        doc = report(dumps=(DUMP, SCHEMA + cost("100", 6, 900, 333, 44) + cost("100", 9, 500, 480, 12)))
        got = outcomes(doc)
        self.assertEqual(got[("stream-drop", "failed_mid_stream: context canceled")]["charged"], 333)
        self.assertEqual(got[("stream-drop", "served")]["charged"], 650)
        self.assertEqual(got[("slow-reader", "served")]["charged"], 480)

    def test_a_request_without_an_outcome_in_the_log_is_counted_as_missing(self):
        cut = line(8, "nonce committed", "g10", escrow="100", nonce=12)
        doc = report(RUN + [sent("smoke", 8, "answered", "devshard-100-12"), sent("smoke", 9, "answered", "devshard-7-7")],
                     log=LOG + cut)
        self.assertEqual(doc["not_in_log"], 2)
        self.assertIn("2 requests of the run have an answer id but no outcome in the log", charges.markdown(doc))
        self.assertEqual(report()["not_in_log"], 0)

    def test_a_run_that_is_not_in_the_log_is_an_error(self):
        with self.assertRaises(SystemExit):
            report(run=[sent("smoke", 2, "answered", "devshard-999-1"), sent("smoke", 3, "answered", "chatcmpl-1")])

    def test_by_key_and_time_without_a_run_file(self):
        doc = report(run=None, key=KEY, since=charges.instant(f"{DAY}05Z"), until=charges.instant(f"{DAY}30Z"))
        self.assertEqual({(r["group"], r["outcome"]): r["requests"] for r in doc["outcomes"]},
                         {("-", "served"): 2, ("-", "failed_before_first_byte: no escrow capacity"): 1,
                          ("-", "limiter 429: queue_depth"): 1, ("-", "body not received 400: connection closed"): 1})
        self.assertEqual(doc["streams"], [])

    def test_the_command_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = {n: os.path.join(tmp, n) for n in ("gateway.log", "dump.sql.gz", "requests.jsonl", "out.json")}
            with open(paths["gateway.log"], "w") as f:
                f.write(LOG)
            with gzip.open(paths["dump.sql.gz"], "wt") as f:
                f.write(DUMP)
            with open(paths["requests.jsonl"], "w") as f:
                f.writelines(json.dumps(r) + "\n" for r in RUN)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = charges.main(["--log", paths["gateway.log"], "--dump", paths["dump.sql.gz"],
                                     "--requests", paths["requests.jsonl"], "--json", paths["out.json"]])
            self.assertEqual(code, 0)
            self.assertIn("| stream-drop | failed_mid_stream: context canceled | 1 | 2 | 2 | 1700 | 310 | 40 |", out.getvalue())
            self.assertIn("## Streams the client dropped or read slowly", out.getvalue())
            with open(paths["out.json"]) as f:
                self.assertEqual(json.load(f)["key_id"], KEY)
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                charges.main(["--log", paths["gateway.log"], "--dump", paths["dump.sql.gz"]])


if __name__ == "__main__":
    unittest.main()
