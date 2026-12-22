import contextlib
import copy
import io
import json
import os
import tempfile
import unittest

import compare

M8, TH = "Qwen/Qwen3-8B", "Qwen/Qwen3-4B-Thinking-2507"


def hba(epochs=((534, "2026-12-10T08:00:00Z", "2026-12-10T10:00:00Z"),), served=7000, hosts=("aaaa1111", "bbbb2222")):
    return {
        "epochs": [list(e) for e in epochs],
        "client": [
            {"gateway": "gw", "model": M8, "epoch": "all", "window": "outside", "sent": 7200, "completed": served,
             "completed_share": served / 7200, "first_token_p50_s": 0.4, "first_token_p95_s": 1.2,
             "total_p50_s": 6.8, "total_p95_s": 10.5, "refusals": {"http_503: overloaded": 7200 - served}},
        ],
        "requests": [
            {"model": M8, "epoch": "all", "window": "outside", "requests": 7200,
             "outcomes": {"served": served, "failed_before_first_byte": 7200 - served},
             "requests_with_attempts": 7200, "attempts_per_request": 1.5, "more_than_one_attempt": 720},
        ],
        "hosts": [
            {"host": h, "model": M8, "epoch": "all", "window": w, "attempts": 100, "outcomes": {"won": won, "empty_stream": 5},
             "first_token_p50_ms": 80, "first_token_p95_ms": 900, "longest_pause_ms": pause, "failures_to_client": 1}
            for h in hosts for w, won, pause in (("outside", 90, 300), ("PoC", 0 if h == hosts[-1] else 40, 4000))
        ],
        "hosts_per_epoch": [{"host": h, "model": M8, "epoch": "all", "assigned_nonces": 500, "misses": 3, "invalid": 1,
                             "timeouts_applied": 0} for h in hosts],
        "quarantine": [{"host": hosts[0], "model": M8, "mechanism": "cut-off", "applied": "yes", "duration_s": 5.0,
                        "status": "PASS"}],
    }


def escrow(gateway, status="PASS", difference=0, epoch=534):
    part = {"status": status, "difference": difference}
    return {"gateway": gateway, "epoch": epoch, "build": "6.1.0", "balance": part, "chain": part, "nonces": part,
            "refund": part}


def health_log(tmp, *lines):
    path = os.path.join(tmp, "snapshots.log")
    with open(path, "w", encoding="utf-8") as fh:
        fh.writelines(f"2026-12-10T{at}Z health {host} restarts/started/status=0 {started} running "
                      f"| mem 1GiB / 121.5GiB | rss {rss}MiB{rest}\n" for at, host, started, rss, rest in lines)
    return path


def sample(label="6.0.3", node="node0", limit="100", **kw):
    return compare.Sample(label, node, limit, kw.pop("doc", None) or hba(**kw))


def rows(doc, name):
    return {tuple(v for k, v in r.items() if k in ("stream", "host", "model", "window", "mechanism", "condition")): r
            for r in doc[name]}


class Compare(unittest.TestCase):
    def test_the_same_conditions_have_no_difference(self):
        doc = compare.compare(sample(), sample(label="6.1.0"))
        self.assertEqual(doc["differences"], [])
        self.assertIn("overlap for 2.0 h of 2.0 h", doc["time"])
        cond = rows(doc, "conditions")
        self.assertEqual(cond[(f"Request rate, gateway log, {M8}, 1/s",)]["a"], "1.000")
        self.assertEqual(cond[(f"Hosts that served {M8}, in PoC windows",)]["a"], "aaaa1111")

    def test_a_model_without_requests_has_no_rate_row(self):
        doc = hba()
        doc["requests"].append(dict(doc["requests"][0], model="unknown", requests=0))
        cond = rows(compare.compare(sample(doc=doc), sample(label="6.1.0")), "conditions")
        self.assertNotIn(("Request rate, gateway log, unknown, 1/s",), cond)

    def test_node_limit_hosts_and_time_are_named_when_they_differ(self):
        later = ((610, "2026-12-16T15:00:00Z", "2026-12-16T17:00:00Z"),)
        doc = compare.compare(sample(), sample("6.1.0", "node2", "5", epochs=later, hosts=("aaaa1111", "cccc3333")))
        named = " ".join(doc["differences"])
        for word in ("Node: node0 and node2", "Admission limit: 100 and 5", "Epochs: 534 to 534 and 610 to 610",
                     "aaaa1111, bbbb2222 and aaaa1111, cccc3333"):
            self.assertIn(word, named)
        self.assertNotIn("Build", named)
        self.assertEqual(doc["time"], "The samples do not overlap in time: before and after.")

    def test_shares_and_their_difference_in_points(self):
        doc = compare.compare(sample(), sample(label="6.1.0", served=6480))
        client = rows(doc, "client")[("all", M8, "outside")]
        self.assertEqual([round(v, 4) for v in client["completed_share"]], [0.9722, 0.9])
        self.assertEqual(client["total_s"], [[6.8, 10.5], [6.8, 10.5]])
        self.assertEqual(rows(doc, "requests")[(M8, "outside")]["attempts_per_request"], [1.5, 1.5])
        text = compare.markdown(doc, "T")
        self.assertIn("| 97.2 % / 90.0 % | -7.2 |", text)
        self.assertIn("| http_503: overloaded | 200 / 720 |", text)

    def test_epoch_rows_are_summed_and_their_percentiles_dropped(self):
        two = hba()
        second = copy.deepcopy(two["client"][0])
        second.update(sent=800, completed=0, refusals={"http_502: empty content stream": 800})
        two["client"].append(second)
        doc = compare.compare(sample(doc=two), sample(label="6.1.0"))
        client = rows(doc, "client")[("all", M8, "outside")]
        self.assertEqual(client["sent"], [8000, 7200])
        self.assertEqual(client["total_s"][0], [None, None])
        self.assertEqual(client["total_s"][1], [6.8, 10.5])

    def test_load_streams_stay_apart_when_both_sides_name_them(self):
        def two_streams():
            doc = hba()
            extra = copy.deepcopy(doc["client"][0])
            extra.update(gateway="repeat", sent=10, completed=10, refusals={})
            doc["client"].append(extra)
            return doc
        doc = compare.compare(sample(doc=two_streams()), sample(label="6.1.0", doc=two_streams()))
        self.assertEqual(sorted(r["stream"] for r in doc["client"]), ["gw", "repeat"])
        doc = compare.compare(sample(doc=two_streams()), sample(label="6.1.0"))
        self.assertEqual([r["stream"] for r in doc["client"]], ["all"])

    def test_a_host_on_one_side_only(self):
        doc = compare.compare(sample(), sample(label="6.1.0", hosts=("aaaa1111", "cccc3333")))
        host = rows(doc, "hosts")[("bbbb2222", M8, "outside")]
        self.assertEqual(host["attempts"], [100, 0])
        self.assertEqual(host["won_share"], [0.9, None])
        self.assertIn("| bbbb2222 | Qwen/Qwen3-8B | outside | 100 / 0 | 90.0 % / — | — |", compare.markdown(doc, "T"))

    def test_quarantine_counts(self):
        b = hba()
        b["quarantine"] += [dict(b["quarantine"][0], applied="no", status="FAIL", duration_s=30.0)]
        doc = compare.compare(sample(), sample(label="6.1.0", doc=b))
        row = rows(doc, "quarantine")[(M8, "cut-off")]
        self.assertEqual((row["events"], row["applied"], row["seconds"]), ([1, 2], [1, 1], [5.0, 35.0]))
        self.assertEqual(row["statuses"][1], {"PASS": 1, "FAIL": 1})

    def test_money_by_gateway_and_skip_without_a_report(self):
        report = {"escrows": [escrow("gdc-node0"), escrow("gdc-node0", "FAIL", -40), escrow("gdc-node2")]}
        a = compare.Sample("6.0.3", "node0", "100", hba(), report, "gdc-node0")
        doc = compare.compare(a, sample(label="6.1.0"))
        self.assertEqual(doc["money"][0]["escrows"], 2)
        self.assertEqual(doc["money"][0]["checks"]["refund"], {"statuses": {"PASS": 1, "FAIL": 1}, "difference": 40})
        self.assertIsNone(doc["money"][1])
        text = compare.markdown(doc, "T")
        self.assertIn("| refund = remainder on chain | FAIL 1, PASS 1; difference 40 | not given |", text)
        self.assertIn("`SKIP`: no Economic Auditor report was given.", compare.markdown(compare.compare(sample(), sample()), "T"))

    def test_refusals_with_the_same_count_keep_one_order(self):
        doc = hba()
        doc["client"][0]["refusals"] = {name: 4 for name in ("timeout", "http_502: b", "http_503: a", "http_503: c")}
        got = [r["refusal"] for r in compare.compare(sample(doc=doc), sample(label="6.1.0"))["refusals"]]
        self.assertEqual(got, ["http_503: overloaded", "http_502: b", "http_503: a", "http_503: c", "timeout"])

    def test_money_of_the_sample_epochs_only(self):
        later = ((610, "2026-12-16T15:00:00Z", "2026-12-16T17:00:00Z"),)
        report = {"escrows": [escrow("gw"), escrow("gw", "FAIL", -40, epoch=610), escrow("gw", epoch=611)]}
        before = compare.Sample("old", "node0", "100", hba(), report, "gw")
        after = compare.Sample("new", "node0", "100", hba(epochs=later), report, "gw")
        doc = compare.compare(before, after)
        self.assertEqual([m["escrows"] for m in doc["money"]], [1, 1])
        self.assertEqual(doc["money"][0]["checks"]["refund"], {"statuses": {"PASS": 1}, "difference": 0})
        self.assertEqual(doc["money"][1]["checks"]["refund"], {"statuses": {"FAIL": 1}, "difference": 40})

    def test_health_lines(self):
        old, new = "2026-12-04T08:40:50Z", "2026-12-10T09:00:00Z"
        with tempfile.TemporaryDirectory() as tmp:
            path = health_log(
                tmp, ("07:55:13", "gdc-node0", old, 1070, " | rejections model=a,reason=queue_depth 100; model=b,reason=x 5"),
                ("08:10:13", "gdc-node0", old, 1300, " | rejections model=a,reason=queue_depth 160 | image x y"),
                ("09:10:13", "gdc-node0", new, 400, " | rejections model=a,reason=queue_depth 20"),
                ("09:10:13", "gdc-node2", "2026-12-09T06:35:33Z", 797, ""))
            with open(path, "a", encoding="utf-8") as fh:
                fh.write("2026-12-10T09:10:13Z snapshot gdc-node0 e534\n")
            a = compare.Sample("6.0.3", "node0", "100", hba(), health=compare.read_health(path, "gdc-node0"))
            self.assertEqual(a.process(), {"lines": 2, "restarts": 1, "rss_first_mib": 1300, "rss_max_mib": 1300,
                                           "limiter_refusals": 75})
            self.assertEqual(len(compare.read_health(path, "gdc-node2")), 1)

    def test_health_lines_of_the_sample_time_only(self):
        old, new = "2026-12-04T08:40:50Z", "2026-12-10T12:30:00Z"
        later = ((536, "2026-12-10T13:00:00Z", "2026-12-10T15:00:00Z"),)
        with tempfile.TemporaryDirectory() as tmp:
            path = health_log(
                tmp, ("08:10:00", "gw", old, 900, " | rejections r 10"), ("09:50:00", "gw", old, 2500, " | rejections r 400"),
                ("12:40:00", "gw", new, 300, " | rejections r 7"), ("13:10:00", "gw", new, 350, " | rejections r 9"),
                ("14:50:00", "gw", new, 500, " | rejections r 30"))
            lines = compare.read_health(path, "gw")
            before = compare.Sample("old", "node0", "100", hba(), health=lines)
            after = compare.Sample("new", "node0", "100", hba(epochs=later), health=lines)
            self.assertEqual(before.process(), {"lines": 2, "restarts": 0, "rss_first_mib": 900, "rss_max_mib": 2500,
                                                "limiter_refusals": 390})
            self.assertEqual(after.process(), {"lines": 2, "restarts": 0, "rss_first_mib": 350, "rss_max_mib": 500,
                                               "limiter_refusals": 23})
            none = compare.Sample("x", "node0", "100", hba(epochs=((540, "2026-12-11T00:00:00Z", "2026-12-11T02:00:00Z"),)),
                                  health=lines)
            self.assertEqual(none.process()["lines"], 0)
            self.assertIn("| Restarts | 0 | — |", compare.markdown(compare.compare(before, none), "T"))

    def test_a_restart_inside_the_sample_counts_the_new_process_in_full(self):
        old, new = "2026-12-04T08:40:50Z", "2026-12-10T08:30:00Z"
        with tempfile.TemporaryDirectory() as tmp:
            path = health_log(tmp, ("08:10:00", "gw", old, 900, " | rejections r 10"),
                              ("08:40:00", "gw", new, 300, " | rejections r 20"),
                              ("08:55:00", "gw", new, 320, " | rejections r 26"))
            a = compare.Sample("6.0.3", "node0", "100", hba(), health=compare.read_health(path, "gw"))
            self.assertEqual((a.process()["restarts"], a.process()["limiter_refusals"]), (1, 26))
            born = health_log(tmp, ("08:40:00", "gw", new, 300, " | rejections r 7"),
                              ("08:55:00", "gw", new, 320, " | rejections r 9"))
            b = compare.Sample("6.0.3", "node0", "100", hba(), health=compare.read_health(born, "gw"))
            self.assertEqual((b.process()["restarts"], b.process()["limiter_refusals"]), (1, 9))
            with open(born, "w", encoding="utf-8") as fh:
                fh.write("2026-12-10T08:40:00Z health gw restarts/started/status=? | mem 1GiB / 121.5GiB | rss 300MiB "
                         "| rejections r 7\n")
            c = compare.Sample("6.0.3", "node0", "100", hba(), health=compare.read_health(born, "gw"))
            self.assertEqual((c.process()["lines"], c.process()["limiter_refusals"]), (1, 0))

    def test_a_health_line_without_a_rejection_counter(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = health_log(tmp, ("08:10:00", "gw", "2026-12-04T08:40:50Z", 900, " | rejections none | image x y"),
                              ("08:25:00", "gw", "2026-12-04T08:40:50Z", 950, " | rejections r 3 | image x y"),
                              ("08:40:00", "gw", "2026-12-04T08:40:50Z", 950, " | rejections r 1.234567e+06; q 4 | image x y"))
            a = compare.Sample("6.0.3", "node0", "100", hba(), health=compare.read_health(path, "gw"))
            self.assertEqual((a.process()["lines"], a.process()["limiter_refusals"]), (3, 1234571))

    def test_an_analyzer_output_without_epochs_is_refused(self):
        old = hba()
        del old["epochs"]
        with self.assertRaises(SystemExit):
            sample(doc=old)

    def test_the_command_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name, doc in (("a", hba()), ("b", hba(served=6480))):
                paths.append(os.path.join(tmp, f"{name}.json"))
                with open(paths[-1], "w", encoding="utf-8") as fh:
                    json.dump(doc, fh)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = compare.main(["--a", "6.0.3", "--a-node", "node0", "--a-limit", "100", "--a-hba", paths[0],
                                     "--b", "6.1.0", "--b-node", "node0", "--b-limit", "100", "--b-hba", paths[1],
                                     "--json", os.path.join(tmp, "c.json")])
            self.assertEqual(code, 0)
            for header in ("## Conditions", "## Client", "## Requests in the gateway log", "## Hosts",
                           "## Hosts per epoch", "## Quarantine", "## Money", "## Gateway process"):
                self.assertIn(header, out.getvalue())
            with open(os.path.join(tmp, "c.json"), encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["b"], "6.1.0")


if __name__ == "__main__":
    unittest.main()
