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


def escrow(gateway, status="PASS", difference=0):
    part = {"status": status, "difference": difference}
    return {"gateway": gateway, "build": "6.1.0", "balance": part, "chain": part, "nonces": part, "refund": part}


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

    def test_health_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "snapshots.log")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("2026-12-10T07:40:13Z snapshot gdc-node0 e533\n"
                         "2026-12-10T07:40:13Z health gdc-node0 restarts/started/status=0 2026-12-04T08:40:50Z running "
                         "| mem 1.01GiB / 121.5GiB | rss 1070MiB | rejections model=a,reason=queue_depth 100; model=b,reason=x 5\n"
                         "2026-12-10T07:55:13Z health gdc-node0 restarts/started/status=0 2026-12-04T08:40:50Z running "
                         "| mem 1.2GiB / 121.5GiB | rss 1300MiB | rejections model=a,reason=queue_depth 160 | image x y\n"
                         "2026-12-10T08:10:13Z health gdc-node0 restarts/started/status=1 2026-12-10T08:00:00Z running "
                         "| mem 0.4GiB / 121.5GiB | rss 400MiB | rejections model=a,reason=queue_depth 20\n"
                         "2026-12-10T08:10:13Z health gdc-node2 restarts/started/status=0 2026-12-09T06:35:33Z running "
                         "| mem 1.1GiB / 62.68GiB | rss 797MiB\n")
            a = compare.Sample("6.0.3", "node0", "100", hba(), health=compare.read_health(path, "gdc-node0"))
            self.assertEqual(a.process(), {"lines": 3, "restarts": 1, "rss_first_mib": 1070, "rss_max_mib": 1300,
                                           "limiter_refusals": 75})
            self.assertEqual(len(compare.read_health(path, "gdc-node2")), 1)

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
