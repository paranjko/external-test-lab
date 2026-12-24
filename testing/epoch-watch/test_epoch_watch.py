import contextlib
import csv
import glob
import gzip
import http.server
import io
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import epoch_watch as ew  # noqa: E402

LENGTH = 100  # blocks per epoch, 10 s a block
T0 = 1_800_000_000  # time of block 0
HEALTH = "restarts/started/status=0 2027-01-01T00:00:00Z running | mem 1MiB / 2MiB | rss 1MiB | rejections none | image a b\n"
LEDGER = """CREATE TABLE accounting_meta (key, value);
CREATE TABLE accounting_escrows (escrow_id, model, creation_epoch, latest_nonce, fee_per_nonce, retired);
CREATE TABLE accounting_slots (escrow_id, slot_id);
CREATE TABLE accounting_money (escrow_id, slot_id, reserved_cost, actual_cost, refunded_cost);
CREATE TABLE accounting_costs (escrow_id, nonce, reserved, actual, status);
CREATE TABLE accounting_service_nonces (escrow_id, slot_id, purpose, count);
INSERT INTO accounting_escrows VALUES ('7', 'Model/A', 10, 5, 0, 1), ('9', 'Model/A', 9, 5, 0, 0);
INSERT INTO accounting_money VALUES ('7', 0, 100, 60, 40), ('9', 0, 60, 60, 0);
INSERT INTO accounting_costs VALUES ('9', 1, 40, 0, 1);
"""


def at(height):
    return ew.iso(T0 + 10 * height)


def settled(escrow, epoch):
    created = {"code": 0, "height": "1", "timestamp": at(1), "txhash": "C", "events": [
        {"type": "devshard_escrow_created", "attributes": [{"key": k, "value": v} for k, v in {
            "escrow_id": escrow, "epoch_index": str(epoch), "creator": "gonka1g", "model_id": "Model/A",
            "amount": "1000"}.items()]}]}
    done = {"code": 0, "height": "2", "timestamp": at(2), "txhash": "S", "events": [
        {"type": "devshard_escrow_settled", "attributes": [{"key": k, "value": v} for k, v in {
            "escrow_id": escrow, "total_payout": "60", "fees": "0", "remainder": "940"}.items()]}],
        "tx": {"body": {"messages": [{"escrow_id": escrow, "nonce": "5", "host_stats": [{"slot_id": 0, "cost": "60"}]}]}}}
    return created, done


class Stand(http.server.BaseHTTPRequestHandler):
    """Chain REST API and Loki. Epoch N starts at block 100 N."""
    epoch, lines, fail, queries, posts = 11, [], None, [], []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if type(self).fail and type(self).fail in self.path:
            self.send_error(500)
            return
        type(self).posts.append((self.path, body))
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        name = url.path.rstrip("/").split("/")
        cls = type(self)
        cls.queries.append(self.path)
        if cls.fail and cls.fail in self.path:
            self.send_error(500)
            return
        if name[-1] == "epoch_info":
            body = {"latest_epoch": {"index": str(cls.epoch), "poc_start_block_height": str(cls.epoch * LENGTH)}}
        elif name[-2] == "epoch_group_data":
            body = {"epoch_group_data": {"poc_start_block_height": str(int(name[-1]) * LENGTH)}}
        elif name[-1] == "params":
            body = {"params": {"epoch_params": {"poc_stage_duration": "6", "poc_exchange_duration": "1",
                                                "poc_validation_delay": "1", "poc_validation_duration": "2"},
                               "devshard_escrow_params": {"create_devshard_fee": "0"}}}
        elif name[-2] == "confirmation_poc_events":
            body = {"events": [{"event_sequence": "0", "generation_start_height": str(int(name[-1]) * LENGTH + 50)}]}
        elif name[-2] == "blocks":
            body = {"block": {"header": {"time": at(int(name[-1]))[:-1] + ".123456789Z"}}}
        elif name[-1] == "txs":
            txs = [t for e, n in (("7", 10), ("9", 9)) for i, t in enumerate(settled(e, n))
                   if (f"escrow_id='{e}'" in q["query"] and ("created" in q["query"]) == (i == 0) and (i == 0 or e == "7"))]
            body = {"tx_responses": txs, "total": str(len(txs))}
        else:
            rows = [r for r in cls.lines if int(q["start"]) <= r[0] < int(q["end"])][:int(q["limit"])]
            if q["query"] != '{host="gdc-node0",container="gateway-v6"}':
                rows = []
            body = {"data": {"result": [{"values": [[str(t), line] for t, line in rows]}] if rows else []}}
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


def gateway_line(height, msg, **kw):
    t = T0 + 10 * height
    return t * 10 ** 9, json.dumps({"time": ew.iso(t), "level": "INFO", "msg": msg, **kw})


class Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Stand)
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, args=(0.02,), daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir, self.out = tmp.name, os.path.join(tmp.name, "out")
        Stand.epoch, Stand.fail, Stand.queries, Stand.posts = 11, None, [], []
        Stand.lines = [row for e in range(8, 13) for row in (
            gateway_line(e * LENGTH + 20, "attempt finished", request=f"r{e}", host="hostAAAA", terminal="won"),
            gateway_line(e * LENGTH + 20, "request finished", request=f"r{e}", model="Model/A", outcome="served"),
            gateway_line(e * LENGTH + 53, "request finished", request=f"q{e}", model="Model/A",
                         outcome="failed_before_first_byte", error="no escrow capacity"))]
        self.answer("health", HEALTH)
        self.answer("ledger", LEDGER)
        for e in range(8, 13):
            self.answer(f"events {e}", '{"events": []}')
            self.answer(f"participants {e}", json.dumps({"epoch_index": e, "participants": [{"participant": "gonka1hostAAAA", "slots": []}]}))
        self.ssh = os.path.join(self.dir, "ssh")
        with open(self.ssh, "w") as f:
            f.write(f'#!/bin/sh\nexec cat "{self.dir}/$1 $2"\n')
        os.chmod(self.ssh, os.stat(self.ssh).st_mode | stat.S_IXUSR)

    def answer(self, command, text, host="gdc-node0"):
        with open(os.path.join(self.dir, f"{host} {command}"), "w") as f:
            f.write(text)

    def poll(self, height, *args, gateways=("gdc-node0=gateway-v6",)):
        with mock.patch.object(ew.time, "time", return_value=T0 + 10 * height), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            rc = ew.main([*gateways, "--out", self.out, "--chain", self.url, "--loki", self.url, "--ssh", self.ssh,
                          "--settle", "200", "--keep-days", "3650", *args])
        self.printed = out.getvalue()
        return rc

    def table(self):
        path = os.path.join(self.out, "epochs.tsv")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return list(csv.DictReader(f, delimiter="\t"))

    def test_a_finished_epoch_gets_both_reports(self):
        self.assertEqual(self.poll(1130), 0, self.printed)
        row, = self.table()
        self.assertEqual({k: row[k] for k in ("epoch", "start_utc", "end_utc", "gateway", "log_lines", "requests",
                                              "served", "money", "problems")},
                         {"epoch": "10", "start_utc": at(1000), "end_utc": at(1100), "gateway": "gdc-node0",
                          "log_lines": "3", "requests": "2", "served": "1", "money": "PASS 1",
                          "problems": ""})
        folder = os.path.join(self.out, "epochs", "e10")
        with open(os.path.join(folder, "windows.tsv")) as f:
            self.assertEqual(f.read().splitlines()[1:], [f"10-PoC\t{at(1000)}\t{at(1010)}", f"10-cPoC/0\t{at(1050)}\t{at(1060)}"])
        with open(os.path.join(folder, "hosts-gdc-node0.json")) as f:
            self.assertEqual({(r["window"], r["requests"]) for r in json.load(f)["requests"]}, {("outside", 1), ("cPoC", 1)})
        with open(os.path.join(folder, "money.json")) as f:
            money = json.load(f)
        self.assertEqual({e["escrow"]: (e["status"], e["build"]) for e in money["escrows"]}, 
                         {"7": ("PASS", "a b"), "9": ("PENDING", "a b")})
        for name in ("hosts-gdc-node0.md", "money.md"):
            self.assertGreater(os.path.getsize(os.path.join(folder, name)), 100)

    def test_no_report_before_the_epoch_settles_and_none_twice(self):
        self.assertEqual(self.poll(1119), 0)
        self.assertEqual([r["epoch"] for r in self.table()], ["9"])
        self.assertEqual(self.poll(1121), 0)
        self.assertEqual(self.poll(1130), 0)
        self.assertEqual([r["epoch"] for r in self.table()], ["9", "10"])
        with open(os.path.join(self.out, "watch.log")) as f:
            self.assertEqual(sum(" health gdc-node0 " in x for x in f), 3)

    def test_a_failed_part_is_retried(self):
        Stand.fail = "query_range"
        self.assertEqual(self.poll(1130), 1)
        self.assertEqual(self.table(), [])
        self.assertIn("FAIL epoch 10 gdc-node0: hosts: ", self.printed)
        Stand.fail = None
        self.assertEqual(self.poll(1131), 0)
        self.assertEqual([(r["epoch"], r["problems"]) for r in self.table()], [("10", "")])

    def test_missed_epochs_are_caught_up_and_a_lost_one_is_recorded(self):
        self.assertEqual(self.poll(1130), 0)
        self.answer("participants 11", '{"participants": []}')
        Stand.epoch = 13
        self.assertEqual(self.poll(1330), 1)
        rows = self.table()
        self.assertEqual([(r["epoch"], r["problems"]) for r in rows],
                         [("10", ""), ("11", "snapshot: the gateway no longer has epoch 11"), ("12", "")])
        self.assertEqual(rows[1]["requests"], "2")
        self.assertEqual(self.poll(1331), 0)

    def test_an_old_epoch_the_chain_no_longer_gives_does_not_stop_the_newer(self):
        windows = ew.Chain.windows

        def broken(chain, epoch):
            if epoch == 11:
                raise TypeError("'NoneType' object is not subscriptable")
            return windows(chain, epoch)

        for name, fail, patch in (("windows", "confirmation_poc_events/11", windows),
                                  ("start", "epoch_group_data/11", windows), ("answer of another shape", None, broken)):
            with self.subTest(name), mock.patch.object(ew.Chain, "windows", patch):
                self.out = os.path.join(self.dir, name)
                Stand.epoch, Stand.fail = 11, None
                self.assertEqual(self.poll(1130), 0)
                Stand.epoch, Stand.fail = 13, fail
                self.assertEqual(self.poll(1330), 1)
                rows = self.table()
                self.assertEqual([(r["epoch"], r["log_lines"], r["money"][:4]) for r in rows],
                                 [("10", "3", "PASS"), ("11", "", "no e"), ("12", "3", "no e")])
                self.assertTrue(rows[1]["problems"].startswith("chain: "), rows[1])
                self.assertEqual((rows[1]["start_utc"], rows[2]["problems"]), ("", ""))
                self.assertEqual(self.poll(1331), 0)

    def test_the_newest_epoch_is_retried_when_the_chain_fails(self):
        Stand.fail = "confirmation_poc_events/10"
        self.assertEqual(self.poll(1130), 1)
        self.assertEqual(self.table(), [])
        Stand.epoch, Stand.fail = 12, None
        self.assertEqual(self.poll(1230), 0)
        self.assertEqual([(r["epoch"], r["problems"]) for r in self.table()], [("10", ""), ("11", "")])

    def alerts(self, name):
        return [a for _, body in Stand.posts for a in body if a["labels"]["alertname"] == name]

    def test_the_daily_summary_goes_once_a_day_and_covers_each_epoch_once(self):
        send = ("--alertmanager", self.url)
        day = ew.DAILY + (T0 // 86400 + 1) * 86400  # the next time a summary is due
        with mock.patch.object(ew, "DAILY", ew.DAILY - (day - T0 - 12300)):  # due at block 1230
            self.assertEqual(self.poll(1130, *send), 0, self.printed)
            self.assertEqual(self.poll(1140, *send), 0)
            first, = self.alerts("EpochWatchDaily")
            Stand.epoch = 12
            self.assertEqual(self.poll(1229, *send), 0)
            self.assertEqual(len(self.alerts("EpochWatchDaily")), 1)
            self.assertEqual(self.poll(1231, *send), 0)
            self.assertEqual(self.poll(1240, *send), 0)
        _, second = self.alerts("EpochWatchDaily")
        self.assertEqual(Stand.posts[0][0], "/api/v2/alerts")
        self.assertEqual(first["annotations"], {
            "epochs": "10-10", "epochs_total": "1", "reported": "1", "requests": "2", "served_percent": "50.0",
            "failed_outside": "0", "escrows": "1", "escrows_bad": "0", "escrows_open": "0"})
        self.assertEqual((second["annotations"]["epochs"], second["annotations"].get("escrows")), ("11-11", None))
        self.assertEqual((first["labels"]["gateway"], first["labels"]["severity"]), ("gdc-node0", "info"))
        self.assertNotEqual(first["labels"]["day"], second["labels"]["day"])
        self.assertEqual(first["endsAt"], ew.iso(T0 + 11300 + ew.ALERT))

    def test_the_summary_adds_epochs_and_counts_failures_outside_the_windows(self):
        self.answer("ledger", LEDGER.replace("100, 60, 40", "100, 60, 41"))
        self.assertEqual(self.poll(1130), 0)
        self.assertEqual(Stand.posts, [])
        Stand.epoch = 12
        Stand.lines += [gateway_line(1130, "request finished", request=f"x{i}", model="Model/A", outcome=outcome)
                        for i, outcome in enumerate(("failed_mid_stream", "failed_before_first_byte", "cache_hit"))]
        Stand.lines.sort()
        self.assertEqual(self.poll(1230, "--alertmanager", self.url), 0)
        alert, = self.alerts("EpochWatchDaily")
        self.assertEqual(alert["annotations"], {
            "epochs": "10-11", "epochs_total": "2", "reported": "2", "requests": "7", "served_percent": "42.9",
            "failed_outside": "2", "escrows": "1", "escrows_bad": "1", "escrows_open": "0"})

    def test_a_summary_not_sent_is_sent_at_the_next_poll(self):
        Stand.fail = "/api/v2/alerts"
        self.assertEqual(self.poll(1130, "--alertmanager", self.url), 1)
        self.assertIn("FAIL EpochWatchDaily", self.printed)
        Stand.fail = None
        self.assertEqual(self.poll(1131, "--alertmanager", self.url), 0)
        self.assertEqual(len(self.alerts("EpochWatchDaily")), 1)

    def test_the_summary_goes_when_the_chain_is_down(self):
        Stand.fail = "epoch_info"
        self.assertEqual(self.poll(1130, "--alertmanager", self.url), 1)
        alert, = self.alerts("EpochWatchDaily")
        self.assertEqual(alert["annotations"], {"epochs": "none", "epochs_total": "0", "reported": "0"})

    def test_problems_in_a_message_are_short_and_without_addresses(self):
        text = ew.brief("ssh: connect to 203.0.113.7 port 22; " + "x" * 400)
        self.assertEqual((len(text), text[:41]), (300, "ssh: connect to <address> port 22; xxxxxx"))

    def test_an_incomplete_epoch_is_told_once_with_its_reason(self):
        send = ("--alertmanager", self.url)
        self.assertEqual(self.poll(1130), 0)
        Stand.epoch, Stand.fail = 12, "confirmation_poc_events/11"
        self.assertEqual(self.poll(1230, *send), 1)
        self.assertEqual(self.alerts("EpochWatchIncomplete"), [])
        Stand.epoch = 13
        self.answer("events 12", '{"events": []}')
        self.assertEqual(self.poll(1330, *send), 1)
        self.assertEqual(self.poll(1331, *send), 0)
        alert, = self.alerts("EpochWatchIncomplete")
        self.assertEqual((alert["labels"]["epoch"], alert["labels"]["gateway"]), ("11", "gdc-node0"))
        self.assertTrue(alert["annotations"]["problems"].startswith("chain: "))
        with mock.patch.object(ew, "DAILY", ew.DAILY - 86400):  # the next day
            self.assertEqual(self.poll(1332, *send), 0)
        notes = self.alerts("EpochWatchDaily")[-1]["annotations"]
        self.assertEqual((notes["epochs"], notes["epochs_total"], notes["reported"]), ("11-12", "2", "1"))

    def test_a_warning_not_sent_is_sent_once_alertmanager_is_back(self):
        send = ("--alertmanager", self.url)
        self.assertEqual(self.poll(1130, *send), 0)
        Stand.lines = [r for r in Stand.lines if not 1100 <= (r[0] / 10 ** 9 - T0) / 10 < 1200]
        Stand.epoch, Stand.fail = 13, "/api/v2/alerts"
        self.assertEqual([self.poll(1330, *send), self.poll(1331, *send)], [1, 1])
        self.assertEqual(self.alerts("EpochWatchIncomplete"), [])
        Stand.fail = None
        self.assertEqual([self.poll(1332, *send), self.poll(1333, *send)], [0, 0])
        alert, = self.alerts("EpochWatchIncomplete")
        self.assertEqual(alert["labels"]["epoch"], "11")
        self.assertEqual([r["epoch"] for r in self.table()], ["10", "11", "12"])

    def test_one_gateway_down_keeps_the_report_of_the_other(self):
        two = ("gdc-node0=gateway-v6", "gdc-node2=gateway-v61")
        self.assertEqual(self.poll(1130, gateways=two), 1)
        self.assertIn("FAIL health gdc-node2: health: ", self.printed)
        self.assertTrue(os.path.exists(os.path.join(self.out, "epochs/e10/hosts-gdc-node0.md")))
        Stand.epoch = 12
        self.poll(1230, gateways=two)
        rows = {(r["epoch"], r["gateway"]): r for r in self.table()}
        self.assertEqual(rows["10", "gdc-node0"]["problems"], "")
        self.assertIn("hosts: no gateway log in Loki", rows["10", "gdc-node2"]["problems"])
        self.assertNotIn(("11", "gdc-node0"), rows)

    def test_an_unread_chain_is_a_problem_and_not_a_pass(self):
        Stand.fail = "/txs"
        self.assertEqual(self.poll(1130), 1)
        self.assertIn("money: fetch: ", self.printed)
        self.assertEqual(self.table(), [])

    def test_a_dead_chain_api_fails_the_poll(self):
        Stand.fail = "epoch_info"
        self.assertEqual(self.poll(1130), 1)
        self.assertIn("FAIL HTTPError", self.printed)

    def test_pages_of_the_log_lose_and_repeat_nothing(self):
        for name, times in (("each its own time", range(10)), ("a time across pages", [0, 1, 1, 1, 2, 2, 3, 4, 4, 5])):
            with self.subTest(name), mock.patch.object(ew, "PAGE", 3):
                Stand.lines = [(T0 * 10 ** 9 + t, f"line {i}") for i, t in enumerate(times)]
                if name.startswith("a time"):
                    with self.assertRaisesRegex(ValueError, "over 3 log lines at one time"):
                        list(ew.read_loki(self.url, "gdc-node0", "gateway-v6", T0, T0 + 1))
                    ew.PAGE = 4
                got = list(ew.read_loki(self.url, "gdc-node0", "gateway-v6", T0, T0 + 1))
                self.assertEqual(got, [f"line {i}" for i in range(10)])

    def test_raw_data_is_pruned_and_reports_stay(self):
        self.poll(1130)
        for path in glob.glob(os.path.join(self.out, "**"), recursive=True):
            if os.path.isfile(path):
                os.utime(path, (T0, T0))
        with open(os.path.join(self.out, "settlements.jsonl"), "a") as f:
            f.write(json.dumps({"escrow_id": "1", "read_at": at(0)}) + "\n")
        self.assertEqual(self.poll(1140, "--keep-days", "0.1"), 0)
        self.assertEqual(glob.glob(os.path.join(self.out, "ledger/*")) + glob.glob(os.path.join(self.out, "epochs/*/*.gz")), [])
        self.assertTrue(os.path.exists(os.path.join(self.out, "epochs/e10/money.md")))
        with open(os.path.join(self.out, "settlements.jsonl")) as f:
            self.assertNotIn("1", [json.loads(x)["escrow_id"] for x in f])
        self.assertEqual(len(self.table()), 1)

    def test_a_dump_is_whole(self):
        self.poll(1130)
        self.assertEqual(glob.glob(os.path.join(self.out, "ledger/*.part")), [])
        path, = glob.glob(os.path.join(self.out, "ledger/gdc-node0-accounting-e11-*.sql.gz"))
        with gzip.open(path, "rt") as f:
            self.assertEqual(f.read(), LEDGER)


if __name__ == "__main__":
    unittest.main()
