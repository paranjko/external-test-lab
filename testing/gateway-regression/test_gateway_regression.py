"""Self-test of the pack against the local stub: no network beyond 127.0.0.1."""
import argparse, contextlib, io, json, os, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gateway_regression as gr  # noqa: E402
from stub_gateway import Stub  # noqa: E402

CLIENT = "client-key-for-the-self-test-0001"
ADMIN = "admin-key-for-the-self-test-00002"
FAST = ["--stall", "2", "--same", "2", "--fresh", "3", "--parallel", "4", "--drop-wait", "0.3"]


def run(groups, faults=(), admin=True, extra=()):
    with Stub(CLIENT, ADMIN, faults=faults) as stub, tempfile.TemporaryDirectory() as tmp:
        env = {"GATEWAY_URL": stub.url, "GATEWAY_CLIENT_KEY": CLIENT}
        if admin:
            env["GATEWAY_ADMIN_KEY"] = ADMIN
        report = os.path.join(tmp, "report.json")
        out = io.StringIO()
        argv = FAST + ["--report", report] + [a for g in groups for a in ("--group", g)] + list(extra)
        with contextlib.redirect_stdout(out):
            code = gr.main(argv, env)
        with open(report) as f:
            raw = f.read()
        return code, json.loads(raw)["results"], out.getvalue() + raw, stub


def verdicts(rows, group):
    return {r["check"]: r["verdict"] for r in rows if r["group"] == group}


class Healthy(unittest.TestCase):
    def test_every_group_passes(self):
        code, rows, text, _ = run(list(gr.GROUPS))
        failed = [r for r in rows if r["verdict"] != "PASS"]
        self.assertEqual(failed, [])
        self.assertEqual(code, 0)
        self.assertEqual({r["group"] for r in rows}, set(gr.GROUPS))
        self.assertNotIn(CLIENT, text)
        self.assertNotIn(ADMIN, text)

    def test_smoke_covers_every_model_both_ways(self):
        _, rows, _, _ = run(["smoke"])
        self.assertEqual(set(verdicts(rows, "smoke")),
                         {"m/one non-stream", "m/one stream", "m/two non-stream", "m/two stream"})

    def test_models_from_the_environment(self):
        with Stub(CLIENT, ADMIN) as stub, contextlib.redirect_stdout(io.StringIO()):
            rep = gr.run({"GATEWAY_URL": stub.url, "GATEWAY_CLIENT_KEY": CLIENT, "GATEWAY_MODELS": "m/two"},
                         ["smoke"], argparse.Namespace())
        self.assertEqual({r["check"] for r in rep.rows}, {"m/two non-stream", "m/two stream"})

    def test_drop_is_seen_by_the_stub(self):
        _, rows, _, stub = run(["stream-drop"])
        self.assertEqual(verdicts(rows, "stream-drop"), {"client drops mid-stream": "PASS"})
        self.assertEqual(stub.counts["client_cancelled"], 1)

    def test_without_admin_key_admin_checks_skip(self):
        code, rows, _, _ = run(["admin", "body-stall", "cache"], admin=False)
        self.assertEqual(code, 0)
        skipped = {r["check"] for r in rows if r["verdict"] == "SKIP"}
        self.assertEqual(skipped, {"admin state with the admin key", "metrics with the admin key", "unknown escrow",
                                   "refusal in the response counter", "cache hit counter"})


class NoTarget(unittest.TestCase):
    def test_skip_without_settings(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as out:
            code = gr.main(["--report", os.path.join(tmp, "r.json"), "--markdown", os.path.join(tmp, "s.md")], {})
            with open(os.path.join(tmp, "r.json")) as f:
                rows = json.load(f)["results"]
            with open(os.path.join(tmp, "s.md")) as f:
                summary = f.read()
        self.assertEqual(code, 0)
        self.assertEqual({r["verdict"] for r in rows}, {"SKIP"})
        self.assertEqual(len(rows), len(gr.GROUPS))
        self.assertIn("is not set", out.getvalue())
        self.assertIn("FAIL 0", summary)


class Addresses(unittest.TestCase):
    def check(self, env):
        with contextlib.redirect_stdout(io.StringIO()):
            return gr.run(env, ["smoke"], argparse.Namespace()).rows

    def test_keys_never_go_over_plain_http(self):
        for env in ({"GATEWAY_URL": "http://gateway.invalid"},
                    {"GATEWAY_URL": "https://gateway.invalid", "GATEWAY_ADMIN_URL": "http://gateway.invalid"},
                    {"GATEWAY_URL": "ftp://gateway.invalid"}):
            rows = self.check({**env, "GATEWAY_CLIENT_KEY": CLIENT, "GATEWAY_ADMIN_KEY": ADMIN})
            self.assertEqual([(r["group"], r["verdict"]) for r in rows], [("setup", "FAIL")], env)
            self.assertIn("nothing was sent", rows[0]["detail"])

    def test_model_names_are_masked(self):
        with Stub(CLIENT, ADMIN, models=[f"leak-{CLIENT}"]) as stub, tempfile.TemporaryDirectory() as tmp:
            report = os.path.join(tmp, "r.json")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                gr.main(FAST + ["--group", "smoke", "--report", report],
                        {"GATEWAY_URL": stub.url, "GATEWAY_CLIENT_KEY": CLIENT})
            with open(report) as f:
                text = out.getvalue() + f.read()
        self.assertIn("leak-***", text)
        self.assertNotIn(CLIENT, text)


class Faults(unittest.TestCase):
    """Each broken behaviour of the stub must turn its check to FAIL and the exit code to 1."""

    def assert_fail(self, groups, fault, group, check):
        code, rows, _, _ = run(groups, faults=[fault])
        self.assertEqual(verdicts(rows, group).get(check), "FAIL", rows)
        self.assertEqual(code, 1)

    def test_wrong_key_accepted(self):
        self.assert_fail(["keys"], "wrong_key_ok", "keys", "wrong key")

    def test_bad_json_crashes(self):
        self.assert_fail(["bad-client"], "bad_json_500", "bad-client", "malformed_json")

    def test_no_cache(self):
        self.assert_fail(["cache"], "no_cache", "cache", "repeat non-stream")
        self.assert_fail(["cache"], "no_cache", "cache", "cache hit counter")

    def test_stall_poisons_later_requests(self):
        self.assert_fail(["body-stall"], "stall_poisons", "body-stall", "requests after it")

    def test_stall_not_refused(self):
        self.assert_fail(["body-stall"], "stall_waits", "body-stall", "stalled request refused")

    def test_admin_open(self):
        self.assert_fail(["admin"], "admin_open", "admin", "GET /v1/admin/state closed")

    def test_path_bypass(self):
        self.assert_fail(["admin"], "path_bypass", "admin", "GET /v1/admin/../admin/state no bypass")

    def test_drop_breaks_later_requests(self):
        self.assert_fail(["stream-drop"], "drop_breaks", "stream-drop", "client drops mid-stream")


class Parsing(unittest.TestCase):
    def test_metric_sum(self):
        text = 'devshard_http_requests_total{status="400"} 2\ndevshard_http_requests_total{status="200"} 5\n' \
               'devshard_http_requests_total_created 9\n'
        self.assertEqual(gr.metric_sum(text, "devshard_http_requests_total", status="400"), 2)
        self.assertEqual(gr.metric_sum(text, "devshard_http_requests_total"), 7)
        self.assertIsNone(gr.metric_sum(text, "devshard_gateway_cache_hits_total"))
        self.assertIsNone(gr.metric_sum(None, "devshard_http_requests_total"))

    def test_sse_view(self):
        body = (b'data: {"id":"a","choices":[{"delta":{"content":"O"}}]}\n\n'
                b'data: {"id":"a","choices":[{"delta":{"content":"K"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
        self.assertEqual(gr.sse(body), {"id": "a", "ids": ["a"], "text": "OK", "finish": "stop", "done": True})

    def test_report_hides_keys(self):
        rep = gr.Report(["secret-value-1"])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rep.add("g", "c", "FAIL", "echo secret-value-1 back")
        self.assertNotIn("secret-value-1", out.getvalue() + json.dumps(rep.rows))

    def test_payload_list(self):
        payloads = gr.cases.malformed("m/one")
        self.assertEqual(len(payloads), 23)
        self.assertGreater(len(payloads["oversized_body_11MB"]), 10 << 20)


if __name__ == "__main__":
    unittest.main()
