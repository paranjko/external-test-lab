"""Self-test of the pack against the local stub: no network beyond 127.0.0.1."""
import argparse, contextlib, io, json, os, re, socket, sys, tempfile, threading, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gateway_regression as gr  # noqa: E402
from stub_gateway import Stub  # noqa: E402

CLIENT = "client-key-for-the-self-test-0001"
ADMIN = "admin-key-for-the-self-test-00002"
BASELINE = "baseline-key-for-the-self-test-03"
HARD_MODEL = "Qwen/Qwen3-8B"
FAST = ["--stall", "2", "--same", "2", "--fresh", "3", "--parallel", "4", "--drop-wait", "0.3",
        "--hard-repeats", "2", "--poc-window", "1", "--poc-interval", "0.2", "--chain-poll", "0.2",
        "--slow-pause", "0.6", "--slow-tokens", "3000", "--drop-streams", "2", "--drop-tokens", "3000"]
LONG = {"max_words": 3000}


def run(groups, faults=(), admin=True, extra=(), extra_env=None, models=("m/one", "m/two"), stub_kw=None):
    with Stub(CLIENT, ADMIN, models=models, faults=faults, **(stub_kw or {})) as stub, \
            tempfile.TemporaryDirectory() as tmp:
        env = {"GATEWAY_URL": stub.url, "GATEWAY_CLIENT_KEY": CLIENT,
               "GATEWAY_CHAIN_RPC": stub.url + "/chain-rpc", "GATEWAY_CHAIN_API": stub.url + "/chain-api"}
        if admin:
            env["GATEWAY_ADMIN_KEY"] = ADMIN
        env.update(extra_env or {})
        report, requests = os.path.join(tmp, "report.json"), os.path.join(tmp, "requests.jsonl")
        out = io.StringIO()
        argv = FAST + ["--report", report, "--requests", requests]
        argv += [a for g in groups for a in ("--group", g)] + list(extra)
        with contextlib.redirect_stdout(out):
            code = gr.main(argv, env)
        with open(report) as f, open(requests) as q:
            raw, sent = f.read(), q.read()
        stub.sent = [json.loads(line) for line in sent.splitlines()]
        return code, json.loads(raw)["results"], out.getvalue() + raw + sent, stub


def verdicts(rows, group):
    return {r["check"]: r["verdict"] for r in rows if r["group"] == group}


class Healthy(unittest.TestCase):
    def test_every_group_passes(self):
        groups = [g for g in gr.GROUPS if g not in ("hard-prompts", "slow-reader", "poc-drop")]
        code, rows, text, _ = run(groups)
        failed = [r for r in rows if r["verdict"] != "PASS"]
        self.assertEqual(failed, [])
        self.assertEqual(code, 0)
        self.assertEqual({r["group"] for r in rows}, set(groups))
        self.assertNotIn(CLIENT, text)
        self.assertNotIn(ADMIN, text)

    def test_new_groups_run_only_when_named(self):
        self.assertEqual(set(gr.GROUPS) - set(gr.DEFAULT_GROUPS), {"slow-reader", "poc-start", "poc-drop"})

    def test_every_request_is_written_down(self):
        _, _, text, stub = run(["keys", "stream-drop"])
        ends = [(r["group"], r["status"], r["end"]) for r in stub.sent]
        self.assertEqual(ends, [("keys", 401, "refused"), ("keys", 401, "refused"), ("stream-drop", 200, "dropped"),
                                ("stream-drop", 200, "answered")])
        self.assertTrue(all(r["request"] and r["sent"].endswith("Z") and r["model"] == "m/one" for r in stub.sent))
        self.assertTrue(stub.sent[2]["id"].startswith("chatcmpl-"))
        self.assertNotIn(CLIENT, text)

    def test_no_group_sends_a_request_that_is_not_written_down(self):
        for group in ("smoke", "keys", "bad-client", "body-stall", "cache", "stream-drop", "slow-reader", "poc-start",
                      "poc-drop"):
            with self.subTest(group):
                _, _, _, stub = run([group])
                self.assertEqual(len(stub.sent), stub.counts["chat"])
                self.assertEqual({r["group"] for r in stub.sent}, {group})

    def test_a_stalled_request_is_written_down_with_its_time(self):
        _, _, _, stub = run(["body-stall"])
        stalled = [r for r in stub.sent if r["request"].endswith("-stalled")]
        self.assertEqual([(r["status"], r["end"]) for r in stalled], [(400, "refused")])
        self.assertGreater(stalled[0]["seconds"], 0.4)
        self.assertEqual(sum("-same-" in r["request"] for r in stub.sent), 0)
        _, _, _, stub = run(["body-stall"], faults=["stall_waits"])
        same = [r for r in stub.sent if "-same-" in r["request"]]
        self.assertEqual([(r["status"], r["end"]) for r in same], [(200, "answered")] * 2)
        self.assertTrue(all(r["id"] for r in same))

    def test_a_stream_that_did_not_start_is_written_down(self):
        _, _, _, stub = run(["stream-drop"], faults=["chat_down"])
        self.assertEqual([(r["status"], r["end"]) for r in stub.sent], [(0, "no answer")])

    def test_slow_reader_gets_the_rest_of_the_stream(self):
        code, rows, _, stub = run(["slow-reader"], stub_kw=dict(LONG, chunk_delay=0))
        got = verdicts(rows, "slow-reader")
        self.assertEqual(got, {"m/one: client stops reading for 0.6 s": "INFO", "m/one: next request": "PASS",
                               "m/two: client stops reading for 0.6 s": "INFO", "m/two: next request": "PASS"})
        self.assertTrue(all("[DONE]" in r["detail"] for r in rows if r["verdict"] == "INFO"), rows)
        self.assertEqual((code, stub.counts["slow_reader"]), (0, 2))
        self.assertEqual([r["end"] for r in stub.sent if "-slow-" in r["request"]], ["answered", "answered"])

    def test_slow_reader_cut_by_the_gateway_is_reported(self):
        code, rows, _, stub = run(["slow-reader"], faults=["slow_cut"], stub_kw=dict(LONG, chunk_delay=0))
        cut = [r["detail"] for r in rows if r["verdict"] == "INFO"]
        self.assertTrue(len(cut) == 2 and all(d.startswith("the stream was cut: no [DONE]") for d in cut), rows)
        self.assertEqual((code, stub.counts["slow_cut"]), (0, 2))
        self.assertEqual([r["end"] for r in stub.sent if "-slow-" in r["request"]], ["cut", "cut"])

    def test_slow_reader_without_content_is_skipped(self):
        code, rows, _, _ = run(["slow-reader"], faults=["empty_answers"])
        self.assertEqual(set(verdicts(rows, "slow-reader").values()), {"SKIP"})

    def test_streams_are_dropped_at_the_poc_start(self):
        code, rows, _, stub = run(["poc-drop"], stub_kw=LONG)
        self.assertEqual(verdicts(rows, "poc-drop"), {"m/one: client drops its streams at the PoC start": "PASS",
                                                      "m/two: client drops its streams at the PoC start": "PASS"})
        self.assertTrue(all("2 open streams dropped (2 with content)" in r["detail"] for r in rows), rows)
        self.assertEqual((code, stub.counts["client_cancelled"]), (0, 4))
        dropped = [r for r in stub.sent if r["end"] == "dropped"]
        self.assertEqual((len(dropped), {r["group"] for r in dropped}), (4, {"poc-drop"}))

    def test_streams_are_dropped_before_the_poc_start_ends_them(self):
        code, rows, _, stub = run(["poc-drop"], faults=["poc_aborts"], stub_kw=LONG)
        self.assertEqual((code, set(verdicts(rows, "poc-drop").values())), (0, {"PASS"}), rows)
        self.assertTrue(all("2 open streams dropped" in r["detail"] and "(0 abort)" in r["detail"]
                            for r in rows), rows)

    def test_streams_the_poc_start_ended_are_counted(self):
        _, rows, _, stub = run(["poc-drop"], faults=["poc_aborts"], extra=["--drop-lead", "-2", "--poc-interval", "3"],
                               stub_kw=LONG)
        self.assertEqual(set(verdicts(rows, "poc-drop").values()), {"SKIP"}, rows)
        self.assertTrue(all(re.search(r"0 open streams dropped .*\([1-9]\d* abort\)", r["detail"]) for r in rows), rows)
        self.assertEqual([r["finish"] for r in stub.sent if "-pocdrop-" in r["request"]], ["abort"] * 2)

    def test_requests_without_an_answer_yet_are_dropped_too(self):
        _, rows, _, stub = run(["poc-drop"], faults=["stream_waits"])
        self.assertEqual(set(verdicts(rows, "poc-drop").values()), {"SKIP"}, rows)
        self.assertTrue(all("0 open streams dropped (0 with content), 2 waiting, 0 ended" in r["detail"] for r in rows), rows)
        held = [r for r in stub.sent if "-pocdrop-" in r["request"]]
        self.assertEqual([(r["status"], r["end"]) for r in held], [(0, "dropped")] * 4)
        self.assertLess(max(r["seconds"] for r in held), 2.5)

    def test_no_stream_starts_after_the_drop(self):
        with Stub(CLIENT, ADMIN) as stub:
            env = {"GATEWAY_URL": stub.url, "GATEWAY_CLIENT_KEY": CLIENT}
            pack = gr.Pack(env, argparse.Namespace(drop_tokens=16), gr.Report([]))
            over, live = threading.Event(), {}
            over.set()
            self.assertIsNone(pack.hold("m/one", "late", live, set(), over))
            self.assertEqual((stub.counts["chat"], pack.sent, live), (0, [], {}))

    def test_a_200_between_the_drop_and_the_poc_start_is_not_enough(self):
        code, rows, _, _ = run(["poc-drop"], faults=["poc_breaks"], extra=["--drop-lead", "5", "--poc-window", "2"],
                               stub_kw=LONG)
        self.assertEqual((code, set(verdicts(rows, "poc-drop").values())), (1, {"FAIL"}), rows)
        self.assertTrue(all("requests before the start 200:" in r["detail"] for r in rows), rows)

    def test_poc_drop_skips_without_an_open_stream_or_the_chain(self):
        code, rows, _, _ = run(["poc-drop"], extra=["--drop-streams", "0"])
        self.assertEqual(set(verdicts(rows, "poc-drop").values()), {"SKIP"})
        self.assertTrue(all("no stream was open at the drop" in r["detail"] for r in rows), rows)
        _, rows, _, _ = run(["poc-drop"], extra_env={"GATEWAY_CHAIN_RPC": "", "GATEWAY_CHAIN_API": ""})
        self.assertEqual(verdicts(rows, "poc-drop"), {"client drops its streams at the PoC start": "SKIP"})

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
        self.assertEqual(skipped, {"admin state with the admin key", "metrics with a key", "unknown escrow",
                                   "refusal in the response counter", "cache hit counter"})

    def test_metrics_key_without_admin_key(self):
        _, rows, _, _ = run(["admin", "cache"], admin=False, extra_env={"GATEWAY_METRICS_KEY": ADMIN})
        self.assertEqual(verdicts(rows, "admin")["metrics with a key"], "PASS")
        self.assertEqual(verdicts(rows, "admin")["admin state with the admin key"], "SKIP")
        self.assertEqual(verdicts(rows, "cache")["cache hit counter"], "PASS")

    def test_poc_start_survives_missed_chain_reads(self):
        code, rows, _, _ = run(["poc-start"], faults=["chain_flaky"])
        self.assertEqual(code, 0)
        self.assertEqual(set(verdicts(rows, "poc-start").values()), {"PASS"})

    def test_reasoning_counts_as_an_answer(self):
        code, rows, _, _ = run(["smoke"], faults=["reasoning_only"])
        self.assertEqual(code, 0)
        self.assertEqual(set(verdicts(rows, "smoke").values()), {"PASS"})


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
        self.assertEqual(len(rows), len(gr.DEFAULT_GROUPS))
        self.assertNotIn("poc-start", {r["group"] for r in rows})
        self.assertIn("is not set", out.getvalue())
        self.assertIn("FAIL 0", summary)


class Comparison(unittest.TestCase):
    def run_hard(self, baseline_faults=(), baseline=True, models=("m/one", HARD_MODEL)):
        with Stub(CLIENT, ADMIN, models=models) as build, \
                Stub(BASELINE, ADMIN, models=models, faults=baseline_faults) as base:
            env = {"GATEWAY_URL": build.url, "GATEWAY_CLIENT_KEY": CLIENT}
            if baseline:
                env.update(GATEWAY_BASELINE_URL=base.url, GATEWAY_BASELINE_CLIENT_KEY=BASELINE)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                with tempfile.TemporaryDirectory() as tmp:
                    path = os.path.join(tmp, "requests.jsonl")
                    code = gr.main(FAST + ["--group", "hard-prompts", "--requests", path], env)
                    if baseline:
                        with open(path) as f:
                            self.sent = [json.loads(line) for line in f]
        return code, out.getvalue()

    def test_counts_both_builds_without_a_verdict(self):
        code, out = self.run_hard(baseline_faults=["empty_answers"])
        self.assertEqual(code, 0)
        self.assertEqual(out.count("INFO hard-prompts"), 2)
        self.assertIn("build: answered 2, empty 0, refused 0; baseline: answered 0, empty 2, refused 0", out)
        self.assertNotIn(BASELINE, out)
        self.assertEqual([(r["group"], r["end"]) for r in self.sent], [("hard-prompts", "answered")] * 4)

    def test_prompt_moves_to_a_served_model(self):
        code, out = self.run_hard(models=("m/one",))
        self.assertEqual(code, 0)
        self.assertEqual(out.count("INFO hard-prompts"), 2)
        self.assertIn("m/one, 2 each", out)

    def test_skip_without_baseline(self):
        code, out = self.run_hard(baseline=False)
        self.assertEqual(code, 0)
        self.assertIn("SKIP hard-prompts", out)

    def test_prompts_file(self):
        with open(os.path.join(os.path.dirname(gr.__file__), "hard-prompts.jsonl"), encoding="utf-8") as f:
            prompts = [json.loads(line) for line in f]
        self.assertEqual([p["id"] for p in prompts], ["long-persian-instructions", "long-markdown-page"])
        for p in prompts:
            self.assertEqual(p["messages"][-1]["role"], "user")
            self.assertGreater(len(p["messages"][-1]["content"]), 6000)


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

    def test_small_buffer_tries_every_address(self):
        with socket.create_server(("127.0.0.1", 0)) as closed:
            refused = closed.getsockname()
        with socket.create_server(("127.0.0.1", 0)) as live:
            found = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", to) for to in (refused, live.getsockname())]
            url = gr.urllib.parse.urlsplit("http://gateway.test:1")
            with mock.patch.object(gr.socket, "getaddrinfo", return_value=found):
                with gr.connect(url, 5, rcvbuf=4096) as sock:
                    self.assertEqual(sock.getpeername(), live.getsockname())
            with mock.patch.object(gr.socket, "getaddrinfo", return_value=found[:1]):
                self.assertRaises(ConnectionRefusedError, gr.connect, url, 5, 4096)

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

    def test_capacity_refusals_at_poc_start(self):
        self.assert_fail(["poc-start"], "poc_no_capacity", "poc-start", "m/one: no escrow capacity around the PoC start")

    def test_unreachable_gateway_at_poc_start(self):
        self.assert_fail(["poc-start"], "chat_down", "poc-start", "m/two: no escrow capacity around the PoC start")

    def test_one_model_refused_after_the_poc_start(self):
        code, rows, _, _ = run(["poc-start"], faults=["poc_refuses_second_model"])
        got = verdicts(rows, "poc-start")
        self.assertEqual(got, {"m/one: no escrow capacity around the PoC start": "PASS",
                               "m/two: no escrow capacity around the PoC start": "FAIL"})
        detail = next(r["detail"] for r in rows if r["check"].startswith("m/two"))
        self.assertRegex(detail, r"before 200:\d+( 503:\d+)?; after (200:\d+ )?503:\d+")
        self.assertEqual(code, 1)

    def test_poc_start_samples_every_model_on_both_sides(self):
        models = [f"m/{i}" for i in range(12)]
        code, rows, _, _ = run(["poc-start"], models=models)
        self.assertEqual(set(verdicts(rows, "poc-start").values()), {"PASS"})
        for r in rows:
            self.assertRegex(r["detail"], r"before 200:\d+; after 200:\d+")
        self.assertEqual((len(rows), code), (12, 0))

    def test_model_without_preserved_nodes_is_skipped(self):
        code, rows, _, _ = run(["poc-start"], faults=["poc_refuses_second_model", "preserve_first_only"])
        got = verdicts(rows, "poc-start")
        self.assertEqual(got, {"m/one: no escrow capacity around the PoC start": "PASS",
                               "m/two: no escrow capacity around the PoC start": "SKIP"})
        detail = next(r["detail"] for r in rows if r["check"].startswith("m/two"))
        self.assertIn("kept no node of this model", detail)
        self.assertEqual(code, 0)

    def test_models_off_inference_skipped_during_poc(self):
        groups = ["smoke", "keys", "admin", "cache", "stream-drop"]
        code, rows, _, _ = run(groups, faults=["poc_under_way"])
        skipped = {(r["group"], r["check"]) for r in rows if r["verdict"] == "SKIP"}
        self.assertEqual(skipped, {(g, "m/one: all checks") for g in groups})
        self.assertEqual(verdicts(rows, "smoke"), {"m/one: all checks": "SKIP", "m/two non-stream": "PASS",
                                                   "m/two stream": "PASS"})
        self.assertEqual(code, 0)

    def test_poc_phase_includes_the_exchange(self):
        code, rows, _, _ = run(["smoke"], faults=["poc_under_way", "poc_tail"])
        self.assertEqual(verdicts(rows, "smoke")["m/one: all checks"], "SKIP")
        self.assertEqual(code, 0)

    def test_unknown_snapshot_checks_every_model(self):
        code, rows, _, _ = run(["smoke"], faults=["poc_under_way", "snapshot_flaky"])
        self.assertIn("are unknown", next(r["detail"] for r in rows if r["check"] == "PoC phase"))
        self.assertEqual(verdicts(rows, "smoke")["m/one non-stream"], "FAIL")
        self.assertEqual(code, 1)

    def test_models_off_inference_fail_without_the_chain(self):
        code, rows, _, _ = run(["smoke", "cache"], faults=["poc_under_way"],
                               extra_env={"GATEWAY_CHAIN_RPC": "", "GATEWAY_CHAIN_API": ""})
        self.assertEqual(verdicts(rows, "smoke")["m/one non-stream"], "FAIL")
        self.assertEqual(code, 1)

    def test_slow_reader_breaks_later_requests(self):
        code, rows, _, _ = run(["slow-reader"], faults=["slow_breaks"], stub_kw=dict(LONG, chunk_delay=0))
        self.assertEqual(code, 1)
        self.assertEqual(verdicts(rows, "slow-reader")["m/one: next request"], "FAIL")

    def test_poc_drop_breaks_later_requests(self):
        code, rows, _, _ = run(["poc-drop"], faults=["drop_breaks"], stub_kw=LONG)
        self.assertEqual((code, set(verdicts(rows, "poc-drop").values())), (1, {"FAIL"}))

    def test_poc_drop_with_a_model_the_chain_did_not_keep(self):
        _, rows, _, _ = run(["poc-drop"], faults=["preserve_first_only"], stub_kw=LONG)
        self.assertEqual(verdicts(rows, "poc-drop"), {"m/one: client drops its streams at the PoC start": "PASS",
                                                      "m/two: client drops its streams at the PoC start": "SKIP"})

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
