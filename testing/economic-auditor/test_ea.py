import contextlib
import gzip
import io
import json
import os
import shutil
import subprocess
import sqlite3
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ea  # noqa: E402

SCHEMA = """
CREATE TABLE accounting_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE accounting_escrows (escrow_id TEXT PRIMARY KEY, model TEXT NOT NULL, creation_epoch INTEGER NOT NULL,
  latest_nonce INTEGER NOT NULL, fee_per_nonce INTEGER NOT NULL, retired INTEGER NOT NULL);
CREATE TABLE accounting_slots (escrow_id TEXT NOT NULL, slot_id INTEGER NOT NULL, validator_address TEXT NOT NULL,
  PRIMARY KEY (escrow_id, slot_id));
CREATE TABLE accounting_money (escrow_id TEXT NOT NULL, slot_id INTEGER NOT NULL, reserved_cost INTEGER NOT NULL,
  actual_cost INTEGER NOT NULL, refunded_cost INTEGER NOT NULL, estimated_input INTEGER NOT NULL,
  estimated_error INTEGER NOT NULL, max_tokens INTEGER NOT NULL, input_tokens INTEGER NOT NULL,
  counted_nonces INTEGER NOT NULL, output_tokens INTEGER NOT NULL, tokenized_input INTEGER, tokenized_error INTEGER,
  PRIMARY KEY (escrow_id, slot_id));
CREATE TABLE accounting_costs (escrow_id TEXT NOT NULL, nonce INTEGER NOT NULL, reserved INTEGER NOT NULL,
  actual INTEGER NOT NULL, input_length INTEGER NOT NULL, max_tokens INTEGER NOT NULL, input INTEGER NOT NULL,
  output INTEGER NOT NULL, status INTEGER NOT NULL, PRIMARY KEY (escrow_id, nonce));
CREATE TABLE accounting_service_nonces (escrow_id TEXT NOT NULL, slot_id INTEGER NOT NULL, purpose TEXT NOT NULL,
  count INTEGER NOT NULL, PRIMARY KEY (escrow_id, slot_id, purpose));
"""
MODEL = "Qwen/Qwen3-4B-Thinking-2507"
INVALIDATED = 5


def escrow(eid, epoch=534, retired=False, slots=16, money=None, costs=None, latest=10, fee=10, finalize=0):
    return {"id": eid, "epoch": epoch, "retired": retired, "slots": slots, "money": money or {}, "costs": costs or {},
            "latest": latest, "fee": fee, "finalize": finalize}


def write_dump(run, name, escrows, updated="2026-12-10T08:00:00Z"):
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA)
    c.execute("insert into accounting_meta values ('schema_version', '10'), ('updated_at', ?)", (updated,))
    for e in escrows:
        c.execute("insert into accounting_escrows values (?, ?, ?, ?, ?, ?)",
                  (e["id"], MODEL, e["epoch"], e["latest"], e["fee"], int(e["retired"])))
        for n in range(e["finalize"]):
            c.execute("insert into accounting_service_nonces values (?, ?, 'finalize', 1)", (e["id"], n))
        c.execute("insert into accounting_service_nonces values (?, 0, 'timeout', 3)", (e["id"],))
        for s in range(e["slots"]):
            c.execute("insert into accounting_slots values (?, ?, 'gonka1x')", (e["id"], s))
        for s, (r, a, f) in e["money"].items():
            c.execute("insert into accounting_money values (?, ?, ?, ?, ?, 0, 0, 0, 0, 0, 0, NULL, NULL)",
                      (e["id"], s, r, a, f))
        for n, (r, a, st) in e["costs"].items():
            c.execute("insert into accounting_costs values (?, ?, ?, ?, 0, 0, 0, 0, ?)", (e["id"], n, r, a, st))
    with gzip.open(os.path.join(run, name), "wt") as f:
        f.write("\n".join(c.iterdump()) + "\n")


def settlement(eid, payout, fees, costs=None, height=800732, created_epoch=534, nonce=10, create_fee=0):
    return {"escrow_id": eid, "read_at": "2026-12-10T12:00:00Z",
            "created": [{"height": "790000", "time": "2026-12-10T08:10:00Z", "txhash": "C" * 64,
                         "epoch": str(created_epoch), "creator": "gonka1g", "model_id": MODEL, "amount": "10000",
                         "create_devshard_fee": str(create_fee)}],
            "settled": [] if payout is None else [{
                "height": str(height), "time": "2026-12-10T10:20:27Z", "txhash": "S" * 64, "settler": "gonka1g",
                "total_payout": str(payout), "fees": str(fees), "remainder": str(10000 - payout), "nonce": str(nonce),
                "host_costs": {str(k): str(v) for k, v in (costs or {}).items()}}]}


class Run(unittest.TestCase):
    def setUp(self):
        self.run = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.run)

    def chain(self, *rows):
        with open(os.path.join(self.run, ea.SETTLEMENTS), "a") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")

    def audit(self, **kw):
        report = ea.audit(self.run, **kw)
        ea.markdown(report)
        return report

    def one(self, report, eid="11017"):
        found = [e for e in report["escrows"] if e["escrow"] == eid]
        self.assertEqual(len(found), 1)
        return found[0]


class Balance(Run):
    def test_invalidated_nonce_counted_as_spent_and_refunded(self):
        write_dump(self.run, "gw-accounting-e534-1210-0850.sql.gz",
                   [escrow("11017", costs={216: (2611, 1757, INVALIDATED)})])
        write_dump(self.run, "gw-accounting-e534-1210-0855.sql.gz",
                   [escrow("11017", money={8: (2611, 1757, 2611)})])
        r = self.audit()
        e = self.one(r)
        self.assertEqual((e["balance"]["status"], e["balance"]["difference"]), ("FAIL", 1757))
        self.assertEqual(e["chain"]["status"], "INCONCLUSIVE")
        self.assertEqual(r["verdict"], "FAIL")
        [move] = r["changes"]
        self.assertEqual((move["slot"], move["difference"], move["nonce"], move["nonce_status"], move["escrow_then"]),
                         (8, 1757, 216, "invalidated", "live"))

    def test_no_nonce_when_several_could_explain_the_change(self):
        write_dump(self.run, "gw-accounting-e534-1210-0850.sql.gz",
                   [escrow("11017", costs={216: (100, 60, INVALIDATED), 232: (100, 60, INVALIDATED)})])
        write_dump(self.run, "gw-accounting-e534-1210-0855.sql.gz", [escrow("11017", money={8: (100, 60, 100)})])
        self.assertNotIn("nonce", self.audit()["changes"][0])

    def test_two_slots_that_cancel_both_fail(self):
        write_dump(self.run, "gw-accounting-e535-1210-1056.sql.gz",
                   [escrow("1", retired=True, slots=2, money={0: (1000, 600, 500), 1: (1000, 600, 300)})])
        e = self.one(self.audit(), "1")
        self.assertEqual((e["balance"]["status"], e["balance"]["difference"]), ("FAIL", 0))
        self.assertEqual([s["difference"] for s in e["slots"]], [100, -100])

    def test_open_nonces_are_pending(self):
        write_dump(self.run, "gw-accounting-e534-1210-0855.sql.gz",
                   [escrow("1", money={0: (1000, 600, 400)}, costs={17: (500, 0, 1)})])
        e = self.one(self.audit(), "1")
        self.assertEqual(e["balance"]["status"], "PENDING")
        self.assertIn("1 nonces still open", e["balance"]["note"])

    def test_retired_with_costs_left_is_not_final(self):
        write_dump(self.run, "gw-accounting-e534-1210-0957.sql.gz",
                   [escrow("1", retired=True, money={0: (1000, 600, 400)}, costs={16: (500, 300, 2)})])
        self.assertEqual(self.one(self.audit(), "1")["balance"]["status"], "PENDING")

    def test_dropped_before_final_is_inconclusive(self):
        write_dump(self.run, "gw-accounting-e534-1210-0855.sql.gz",
                   [escrow("1", money={0: (1000, 600, 400)}, costs={16: (500, 0, 1)})])
        write_dump(self.run, "gw-accounting-e537-1210-1457.sql.gz", [escrow("2", epoch=537)])
        self.assertEqual(self.one(self.audit(), "1")["balance"]["status"], "INCONCLUSIVE")

    def test_the_same_dump_read_twice_changes_nothing(self):
        write_dump(self.run, "gw-accounting-e535-1210-1056.sql.gz",
                   [escrow("1", retired=True, money={0: (1000, 700, 400)})])
        once = self.audit()
        shutil.copy(os.path.join(self.run, "gw-accounting-e535-1210-1056.sql.gz"),
                    os.path.join(self.run, "gw-accounting-1210-1056.sql.gz"))
        twice = self.audit()
        self.assertEqual(twice["escrows"], once["escrows"])
        self.assertEqual(twice["changes"], [])
        self.assertEqual(len(twice["unreadable"]), 1)

    def test_one_result_per_escrow_over_its_dumps(self):
        for name, retired in (("e533-1210-0659", False), ("e534-1210-0855", False), ("e535-1210-1056", True)):
            write_dump(self.run, f"gw-accounting-{name}.sql.gz",
                       [escrow("1", epoch=533, retired=retired, money={0: (1000, 600, 400)})])
        r = self.audit()
        self.assertEqual(len(r["escrows"]), 1)
        self.assertEqual(r["escrows"][0]["balance"]["dump"], "2026-12-10T10:56:00Z")

    def test_dump_year_is_the_nearest_to_its_last_update(self):
        for name, updated, want in (("1231-2359", "2027-01-01T00:00:10Z", "2026-12-31T23:59:00Z"),
                                    ("0101-0001", "2026-12-31T23:59:59Z", "2027-01-01T00:01:00Z")):
            run = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, run)
            write_dump(run, f"gw-accounting-e534-{name}.sql.gz",
                       [escrow("1", retired=True, money={0: (1000, 600, 400)})], updated=updated)
            self.assertEqual(self.one(ea.audit(run), "1")["balance"]["dump"], want)

    def test_dumps_keep_their_order_over_new_year(self):
        write_dump(self.run, "gw-accounting-e534-1231-2359.sql.gz",
                   [escrow("1", money={0: (1000, 600, 400)}, costs={16: (500, 0, 1)})],
                   updated="2026-12-31T23:58:30Z")
        write_dump(self.run, "gw-accounting-e534-0101-0001.sql.gz",
                   [escrow("1", retired=True, money={0: (1500, 900, 600)})], updated="2026-12-31T23:59:59Z")
        e = self.one(self.audit(), "1")
        self.assertEqual((e["balance"]["status"], e["balance"]["dump"]), ("PASS", "2027-01-01T00:01:00Z"))

    def test_cut_dump_is_skipped_and_named(self):
        write_dump(self.run, "gw-accounting-e535-1210-1056.sql.gz",
                   [escrow("1", retired=True, money={0: (1000, 700, 300)})])
        with open(os.path.join(self.run, "gw-accounting-e535-1210-1101.sql.gz"), "wb") as f:
            f.write(gzip.compress(b"CREATE TABLE x (")[:20])
        r = self.audit()
        self.assertEqual(r["verdict"], "INCONCLUSIVE")
        self.assertEqual(r["unreadable"][0]["file"], "gw-accounting-e535-1210-1101.sql.gz")


class Chain(Run):
    def final(self, money):
        write_dump(self.run, "gw-accounting-e535-1210-1056.sql.gz", [escrow("1", retired=True, slots=2, money=money)])

    def test_fees_are_not_work(self):
        self.final({0: (6000, 4000, 2000), 1: (5000, 3000, 2000)})
        self.chain(settlement("1", payout=7100, fees=100, costs={0: 4000, 1: 3000}))
        e = self.one(self.audit(), "1")
        self.assertEqual((e["chain"]["status"], e["chain"]["difference"], e["status"]), ("PASS", 0, "PASS"))
        self.assertEqual([s["chain_difference"] for s in e["slots"]], [0, 0])

    def test_balanced_ledger_spent_more_than_chain_paid(self):
        self.final({0: (6000, 4000, 2000), 1: (5000, 3000, 2000)})
        self.chain(settlement("1", payout=6900, fees=100, costs={0: 3800, 1: 3000}))
        r = self.audit()
        e = self.one(r, "1")
        self.assertEqual((e["balance"]["status"], e["chain"]["status"], e["chain"]["difference"]), ("PASS", "FAIL", 200))
        self.assertEqual([s["chain_difference"] for s in e["slots"]], [200, 0])
        self.assertEqual((e["nonces"]["status"], e["refund"]["status"], e["refund"]["difference"],
                          e["refund"]["fee_difference"]), ("PASS", "FAIL", -200, 0))
        self.assertEqual(r["verdict"], "FAIL")

    def test_not_settled_is_pending_and_keeps_the_balance_fail(self):
        self.final({0: (6000, 4000, 3000), 1: (5000, 3000, 2000)})
        self.chain(settlement("1", payout=None, fees=0))
        e = self.one(self.audit(), "1")
        self.assertEqual((e["balance"]["status"], e["chain"]["status"], e["status"]), ("FAIL", "PENDING", "FAIL"))
        self.assertEqual((e["nonces"]["status"], e["refund"]["status"]), ("PENDING", "PENDING"))

    def test_settled_twice_is_inconclusive(self):
        self.final({0: (6000, 4000, 2000)})
        row = settlement("1", payout=4100, fees=100)
        row["settled"] += settlement("1", payout=4100, fees=100, height=800800)["settled"]
        self.chain(row)
        self.assertEqual(self.one(self.audit(), "1")["chain"]["status"], "INCONCLUSIVE")

    def test_an_escrow_of_another_epoch_with_the_same_id(self):
        self.final({0: (6000, 4000, 2000)})
        self.chain(settlement("1", payout=4100, fees=100, created_epoch=12))
        self.assertIn("another epoch", self.one(self.audit(), "1")["chain"]["note"])

    def test_settled_but_gateway_not_final(self):
        write_dump(self.run, "gw-accounting-e534-1210-0957.sql.gz",
                   [escrow("1", retired=True, money={0: (1000, 600, 400)}, costs={16: (500, 300, 2)})])
        self.chain(settlement("1", payout=1000, fees=100))
        e = self.one(self.audit(), "1")
        self.assertEqual((e["chain"]["status"], e["chain"]["chain_work"]), ("PENDING", 900))
        self.assertIn("not final in the last dump, 2026-12-10T09:57:00Z", e["chain"]["note"])

    def test_nonce_count_differs(self):
        self.final({0: (6000, 4000, 2000), 1: (5000, 3000, 2000)})
        self.chain(settlement("1", payout=7100, fees=100, costs={0: 4000, 1: 3000}, nonce=12))
        e = self.one(self.audit(), "1")
        self.assertEqual((e["nonces"]["status"], e["nonces"]["difference"], e["chain"]["status"], e["status"]),
                         ("FAIL", -2, "PASS", "FAIL"))

    def test_refund_counts_the_creation_fee_and_no_finalize_nonce(self):
        write_dump(self.run, "gw-accounting-e535-1210-1056.sql.gz",
                   [escrow("1", retired=True, slots=2, money={0: (6000, 4000, 2000), 1: (5000, 3000, 2000)},
                           latest=12, finalize=2)])
        self.chain(settlement("1", payout=7130, fees=130, costs={0: 4000, 1: 3000}, nonce=12, create_fee=30))
        e = self.one(self.audit(), "1")
        self.assertEqual((e["refund"]["status"], e["refund"]["gateway_fees"], e["refund"]["chain_refund"], e["status"]),
                         ("PASS", 130, 2870, "PASS"))

    def test_refund_fails_on_fees_the_gateway_did_not_count(self):
        write_dump(self.run, "gw-accounting-e535-1210-1056.sql.gz",
                   [escrow("1", retired=True, slots=2, money={0: (6000, 4000, 2000), 1: (5000, 3000, 2000)},
                           latest=12, finalize=4)])
        self.chain(settlement("1", payout=7130, fees=130, costs={0: 4000, 1: 3000}, nonce=12, create_fee=30))
        r = self.audit()
        e = self.one(r, "1")
        self.assertEqual((e["chain"]["status"], e["nonces"]["status"], e["refund"]["status"],
                          e["refund"]["difference"], e["refund"]["fee_difference"]), ("PASS", "PASS", "FAIL", 20, -20))
        self.assertIn("| FAIL +20 (fees -20) |", ea.markdown(r))

    def test_settlement_saved_without_nonce_and_creation_fee(self):
        self.final({0: (6000, 4000, 2000), 1: (5000, 3000, 2000)})
        row = settlement("1", payout=7100, fees=100, costs={0: 4000, 1: 3000})
        del row["settled"][0]["nonce"], row["created"][0]["create_devshard_fee"]
        self.chain(row)
        e = self.one(self.audit(), "1")
        self.assertEqual((e["chain"]["status"], e["nonces"]["status"], e["refund"]["status"], e["status"]),
                         ("PASS", "INCONCLUSIVE", "INCONCLUSIVE", "INCONCLUSIVE"))
        self.assertIn("run fetch again", e["nonces"]["note"])

    def test_latest_saved_line_wins(self):
        self.final({0: (6000, 4000, 2000)})
        self.chain(settlement("1", payout=None, fees=0), settlement("1", payout=4100, fees=100))
        self.assertEqual(self.one(self.audit(), "1")["chain"]["status"], "PASS")


class Builds(Run):
    def health(self, *lines):
        with open(os.path.join(self.run, "snapshots.log"), "w") as f:
            f.write("".join(lines))

    @staticmethod
    def line(t, started, ref, image_id):
        return (f"{t} health gw restarts/started/status=0 {started} running | mem 1GiB / 8GiB | rss 900MiB "
                f"| rejections none | image {ref} {image_id}\n")

    def setUp(self):
        super().setUp()
        write_dump(self.run, "gw-accounting-e535-1210-1056.sql.gz",
                   [escrow("1", retired=True, money={0: (1000, 600, 400)})])
        self.chain(settlement("1", payout=700, fees=100))

    def test_one_image(self):
        self.health(self.line("2026-12-10T08:00:00Z", "2026-12-09T10:00:00.1Z", "gw:v6.0.3", "sha256:aa"))
        self.assertEqual(self.one(self.audit(), "1")["build"], "gw:v6.0.3 sha256:aa")

    def test_restart_on_the_same_image_is_one_build(self):
        self.health(self.line("2026-12-10T08:00:00Z", "2026-12-09T10:00:00Z", "gw:v6.0.3", "sha256:aa"),
                    self.line("2026-12-10T09:15:00Z", "2026-12-10T09:01:00Z", "gw:v6.0.3", "sha256:aa"))
        self.assertEqual(self.one(self.audit(), "1")["build"], "gw:v6.0.3 sha256:aa")

    def test_two_images_while_the_escrow_lived_are_mixed(self):
        self.health(self.line("2026-12-10T08:00:00Z", "2026-12-09T10:00:00Z", "gw:rc3", "sha256:aa"),
                    self.line("2026-12-10T09:15:00Z", "2026-12-10T09:01:00Z", "gw:v6.0.4", "sha256:bb"))
        r = self.audit()
        self.assertEqual(self.one(r, "1")["build"], "mixed: gw:rc3 sha256:aa, gw:v6.0.4 sha256:bb")
        self.assertEqual(self.one(r, "1")["builds"], ["gw:rc3 sha256:aa", "gw:v6.0.4 sha256:bb"])
        self.assertIn("mixed", ea.markdown(r))

    def test_mixed_is_one_label_whatever_came_first(self):
        self.health(self.line("2026-12-10T08:00:00Z", "2026-12-09T10:00:00Z", "gw:v6.0.4", "sha256:bb"),
                    self.line("2026-12-10T09:15:00Z", "2026-12-10T09:01:00Z", "gw:rc3", "sha256:aa"))
        self.assertEqual(self.one(self.audit(), "1")["build"], "mixed: gw:rc3 sha256:aa, gw:v6.0.4 sha256:bb")

    def test_an_image_after_the_settlement_does_not_count(self):
        self.health(self.line("2026-12-10T08:00:00Z", "2026-12-09T10:00:00Z", "gw:rc3", "sha256:aa"),
                    self.line("2026-12-10T11:15:00Z", "2026-12-10T11:01:00Z", "gw:v6.0.4", "sha256:bb"))
        self.assertEqual(self.one(self.audit(), "1")["build"], "gw:rc3 sha256:aa")

    def test_no_record_is_unknown(self):
        e = self.one(self.audit(), "1")
        self.assertEqual((e["build"], e["builds"]), ("unknown", ["unknown"]))

    def test_record_from_after_the_start(self):
        self.health(self.line("2026-12-10T09:15:00Z", "2026-12-10T09:01:00Z", "gw:rc3", "sha256:aa"))
        self.assertEqual(self.one(self.audit(), "1")["build"], "gw:rc3 sha256:aa, start unknown")

    def test_the_collector_health_line_is_read(self):
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "..", "gateway-accounting", "snapshots.sh")) as f:
            code = f.read().split("\"$out\" | python3 -c '", 1)[1].split("')\"", 1)[0]
        docker = ("0 2026-12-09T10:00:00.123456789Z running ghcr.io/org/gateway:v6.0.3 sha256:aa\n"
                  "1.2GiB / 31GiB\nprocess_resident_memory_bytes 9.4e+08\n")
        out = subprocess.run([sys.executable, "-c", code], input=docker, capture_output=True, text=True, check=True)
        self.health(f"2026-12-10T08:00:00Z health gw {out.stdout}")
        self.assertEqual(self.one(self.audit(), "1")["build"], "ghcr.io/org/gateway:v6.0.3 sha256:aa")

    def test_builds_file_for_old_runs(self):
        path = os.path.join(self.run, "builds.tsv")
        with open(path, "w") as f:
            f.write("# host\tsince\tbuild\ngw\t2026-12-01T00:00:00Z\tv6.0.3\n")
        self.assertEqual(self.one(self.audit(builds_file=path), "1")["build"], "v6.0.3")


class Selection(Run):
    def test_no_escrows_is_not_pass(self):
        r = self.audit()
        self.assertEqual(r["verdict"], "NO ESCROWS")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ea.main(["check", self.run]), 2)

    def test_epochs_and_gateway(self):
        write_dump(self.run, "a-accounting-e535-1210-1056.sql.gz",
                   [escrow("1", epoch=533, retired=True), escrow("2", epoch=534, retired=True)])
        write_dump(self.run, "b-accounting-e535-1210-1056.sql.gz", [escrow("3", epoch=534, retired=True)])
        r = self.audit(epochs=ea.epochs_arg("534"), gateways=["a"])
        self.assertEqual([e["escrow"] for e in r["escrows"]], ["2"])
        self.assertEqual(ea.epochs_arg("534-536"), (534, 536))

    def test_exit_codes(self):
        write_dump(self.run, "gw-accounting-e535-1210-1056.sql.gz",
                   [escrow("1", retired=True, money={0: (1000, 600, 400)})])
        self.chain(settlement("1", payout=700, fees=100))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(ea.main(["check", self.run, "--json", os.path.join(self.run, "r.json")]), 0)
        self.assertIn("Verdict: **PASS**", out.getvalue())
        self.chain(settlement("1", payout=800, fees=100))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ea.main(["check", self.run]), 1)


class FakeChain:
    """Serves the chain REST API search like the real one: AND of event conditions, pages of at most `cap`."""

    def __init__(self, txs, cap=100, create_fee="0", pruned=False):
        self.txs, self.cap, self.calls, self.create_fee, self.heights = txs, cap, [], create_fee, []
        self.pruned = pruned

    def __call__(self, url, timeout):
        if isinstance(url, urllib.request.Request):
            height = url.get_header("X-cosmos-block-height")
            if not url.full_url.endswith("/chain-api/productscience/inference/inference/params") or not height:
                raise urllib.error.HTTPError(url.full_url, 400, "bad request", {}, None)
            if self.pruned:
                raise urllib.error.HTTPError(url.full_url, 500, "version does not exist", {}, None)
            self.heights.append(height)
            return io.BytesIO(json.dumps({"params": {"devshard_escrow_params": {
                "create_devshard_fee": self.create_fee, "fee_per_nonce": "10"}}}).encode())
        parts = urllib.parse.urlsplit(url)
        q = urllib.parse.parse_qs(parts.query)
        if parts.path != "/chain-api/cosmos/tx/v1beta1/txs" or sorted(q) != ["limit", "page", "query"]:
            raise urllib.error.HTTPError(url, 400, "bad request", {}, None)
        conds = []
        for cond in q["query"][0].split(" AND "):
            key, _, value = cond.partition("=")
            kind, _, attr = key.partition(".")
            if not attr or not (len(value) > 1 and value[0] == value[-1] == "'"):
                raise urllib.error.HTTPError(url, 400, "bad query", {}, None)
            conds.append((kind, attr, value[1:-1]))
        self.calls.append(q["query"][0])
        found = [t for t in self.txs if all(any(
            e["type"] == kind and {"key": attr, "value": value} in
            [{"key": a["key"], "value": a["value"]} for a in e["attributes"]] for e in t["events"])
            for kind, attr, value in conds)]
        size, page = min(int(q["limit"][0]), self.cap), int(q["page"][0])
        return io.BytesIO(json.dumps({"txs": [], "tx_responses": found[(page - 1) * size:page * size],
                                      "pagination": None, "total": str(len(found))}).encode())


def tx(height, kind, attrs, messages=(), code=0):
    return {"height": str(height), "timestamp": "2026-12-10T10:20:27Z", "txhash": f"{height:064d}", "code": code,
            "tx": {"body": {"messages": list(messages)}},
            "events": [{"type": "transfer", "attributes": []},
                       {"type": kind, "attributes": [{"key": k, "value": v, "index": True} for k, v in attrs.items()]}]}


class Fetch(Run):
    API = "https://chain.example/chain-api"

    def test_saves_creation_settlement_and_slot_costs(self):
        write_dump(self.run, "gw-accounting-e535-1210-1056.sql.gz",
                   [escrow("11017", retired=True, slots=2, money={0: (6000, 4000, 2000), 1: (5000, 3000, 2000)}),
                    escrow("11018", epoch=535)])
        msg = {"@type": "/inference.inference.MsgSettleDevshardEscrow", "escrow_id": "11017", "fees": "100",
               "nonce": "10", "host_stats": [{"slot_id": 0, "cost": "4000"}, {"slot_id": 1, "cost": "3000"}]}
        chain = FakeChain([
            tx(790000, "devshard_escrow_created", {"escrow_id": "11017", "creator": "gonka1g", "amount": "10000",
                                                   "epoch_index": "534", "model_id": MODEL}),
            tx(799000, "devshard_escrow_created", {"escrow_id": "11018", "epoch_index": "535"}),
            tx(800000, "devshard_escrow_settled", {"escrow_id": "11017", "settler": "gonka1g",
                                                   "total_payout": "7100", "fees": "100", "remainder": "2900"},
               [msg]),
            tx(800001, "devshard_escrow_settled", {"escrow_id": "11017", "total_payout": "1", "fees": "0"}, code=5),
        ])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ea.fetch(self.run, self.API, opener=chain, now="2026-12-10T12:00:00Z"), 0)
        saved = ea.read_settlements(self.run)
        self.assertEqual(saved["11017"]["settled"][0]["host_costs"], {"0": "4000", "1": "3000"})
        self.assertEqual(saved["11017"]["created"][0]["epoch"], "534")
        self.assertEqual((saved["11017"]["settled"][0]["nonce"], saved["11017"]["created"][0]["create_devshard_fee"]),
                         ("10", "0"))
        self.assertEqual(chain.heights, ["790000", "799000"])
        self.assertEqual(saved["11018"]["settled"], [])
        e = self.one(self.audit(), "11017")
        self.assertEqual((e["status"], e["chain"]["chain_work"]), ("PASS", 7000))
        self.assertEqual(self.one(self.audit(), "11018")["chain"]["status"], "PENDING")
        chain.calls.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            ea.fetch(self.run, self.API, opener=chain)
        self.assertEqual(chain.calls, ["devshard_escrow_settled.escrow_id='11018'",
                                       "devshard_escrow_created.creator='gonka1g' AND "
                                       "devshard_escrow_created.epoch_index='534'",
                                       "devshard_escrow_created.creator='gonka1g' AND "
                                       "devshard_escrow_created.epoch_index='535'"])

    def test_escrows_of_the_gateway_in_no_dump_are_only_on_chain(self):
        write_dump(self.run, "gw-accounting-e536-1210-1256.sql.gz",
                   [escrow("1", epoch=534, retired=True, money={0: (1000, 600, 400)}),
                    escrow("2", epoch=536)])

        def created(eid, epoch, creator="gonka1g"):
            return tx(int(eid) * 10, "devshard_escrow_created", {"escrow_id": eid, "creator": creator, "amount": "10000",
                                                                  "epoch_index": str(epoch), "model_id": MODEL})
        chain = FakeChain([created("1", 534), created("2", 536), created("3", 535), created("4", 535),
                           created("5", 535), created("6", 535, creator="gonka1other"),
                           tx(800, "devshard_escrow_settled", {"escrow_id": "3", "total_payout": "900", "fees": "100"}),
                           tx(801, "devshard_escrow_settled",
                              {"escrow_id": "1", "total_payout": "700", "fees": "100", "remainder": "9300"},
                              [{"escrow_id": "1", "nonce": "10", "host_stats": [{"slot_id": 0, "cost": "600"}]}])],
                          cap=2)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(ea.fetch(self.run, self.API, opener=chain, now="2026-12-10T13:00:00Z"), 0)
        self.assertIn("3 only on chain", out.getvalue())
        r = self.audit()
        only = {e["escrow"]: e for e in r["escrows"] if e.get("only_on_chain")}
        self.assertEqual(sorted(only), ["3", "4", "5"])
        self.assertEqual((only["3"]["status"], only["3"]["chain"]["chain_work"], only["3"]["epoch"]),
                         ("INCONCLUSIVE", 800, 535))
        self.assertEqual((only["3"]["nonces"]["status"], only["3"]["refund"]["status"]), ("INCONCLUSIVE",) * 2)
        self.assertEqual(self.one(r, "1")["status"], "PASS")
        self.assertEqual([e["escrow"] for e in self.audit(epochs=(534, 534))["escrows"]], ["1"])
        r = self.audit(epochs=(535, 535))
        self.assertEqual(([e["escrow"] for e in r["escrows"]], r["verdict"]), (["3", "4", "5"], "INCONCLUSIVE"))
        self.assertEqual([e["escrow"] for e in self.audit(epochs=(535, 537))["escrows"]], ["2", "3", "4", "5"])

    def test_a_settlement_saved_without_nonce_is_read_again(self):
        write_dump(self.run, "gw-accounting-e535-1210-1056.sql.gz",
                   [escrow("11017", retired=True, slots=2, money={0: (6000, 4000, 2000), 1: (5000, 3000, 2000)})])
        old = settlement("11017", payout=7100, fees=100, costs={0: 4000, 1: 3000})
        del old["settled"][0]["nonce"], old["created"][0]["create_devshard_fee"]
        self.chain(old)
        chain = FakeChain([
            tx(790000, "devshard_escrow_created", {"escrow_id": "11017", "creator": "gonka1g", "amount": "10000",
                                                   "epoch_index": "534", "model_id": MODEL}),
            tx(800000, "devshard_escrow_settled", {"escrow_id": "11017", "total_payout": "7100", "fees": "100",
                                                   "remainder": "2900"},
               [{"escrow_id": "11017", "nonce": "10",
                 "host_stats": [{"slot_id": 0, "cost": "4000"}, {"slot_id": 1, "cost": "3000"}]}])])
        self.assertEqual(self.one(self.audit(), "11017")["status"], "INCONCLUSIVE")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ea.fetch(self.run, self.API, opener=chain, now="2026-12-16T12:00:00Z"), 0)
        self.assertEqual(chain.heights, ["790000"])
        self.assertNotIn("devshard_escrow_created.escrow_id='11017'", chain.calls)
        self.assertEqual(self.one(self.audit(), "11017")["status"], "PASS")
        chain.calls.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            ea.fetch(self.run, self.API, opener=chain)
        self.assertEqual(chain.calls[:1], ["devshard_escrow_created.creator='gonka1g' AND "
                                           "devshard_escrow_created.epoch_index='534'"])

    def test_without_params_at_the_creation_height_only_the_refund_is_open(self):
        write_dump(self.run, "gw-accounting-e535-1210-1056.sql.gz",
                   [escrow("11017", retired=True, slots=2, money={0: (6000, 4000, 2000), 1: (5000, 3000, 2000)})])
        chain = FakeChain([
            tx(790000, "devshard_escrow_created", {"escrow_id": "11017", "creator": "gonka1g", "amount": "10000",
                                                   "epoch_index": "534", "model_id": MODEL}),
            tx(800000, "devshard_escrow_settled", {"escrow_id": "11017", "total_payout": "7100", "fees": "100",
                                                   "remainder": "2900"},
               [{"escrow_id": "11017", "nonce": "10",
                 "host_stats": [{"slot_id": 0, "cost": "4000"}, {"slot_id": 1, "cost": "3000"}]}])], pruned=True)
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(ea.fetch(self.run, self.API, opener=chain, now="2026-12-16T12:00:00Z"), 0)
        self.assertIn("1 without creation fee", out.getvalue())
        e = self.one(self.audit(), "11017")
        self.assertEqual((e["chain"]["status"], e["nonces"]["status"], e["refund"]["status"]),
                         ("PASS", "PASS", "INCONCLUSIVE"))

    def test_a_refused_request_is_an_error_and_saves_nothing(self):
        write_dump(self.run, "gw-accounting-e535-1210-1056.sql.gz", [escrow("1")])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(ea.fetch(self.run, "https://chain.example/wrong", opener=FakeChain([])), 1)
        self.assertEqual(ea.read_settlements(self.run), {})


if __name__ == "__main__":
    unittest.main()
