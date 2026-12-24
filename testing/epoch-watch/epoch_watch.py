#!/usr/bin/env python3
"""Epoch watch: collect the data of each finished epoch and run both analyzers on it.

One call is one poll. It writes a health line per gateway and, once a finished epoch has
settled, its report. A timer calls it every 15 minutes. See README.md.
"""
import argparse
import collections
import csv
import datetime
import glob
import gzip
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
INFERENCE = "/productscience/inference/inference"
PAGE = 5000  # the default entry limit of a Loki query
DAILY = 3600  # seconds after 00:00 UTC of the daily summary
ALERT = 3600  # seconds an alert stays active, so Alertmanager can retry a failed send
COLUMNS = ("epoch", "start_utc", "end_utc", "made_utc", "gateway", "log_lines", "requests", "served",
           "money", "problems")


def iso(seconds):
    return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def seconds(text):
    return datetime.datetime.fromisoformat(text[:19] + "+00:00").timestamp()


def brief(problems):
    """Problems for a message: no addresses, 300 characters at most."""
    return re.sub(r"\b\d+(\.\d+){3}\b", "<address>", problems)[:300]


def get_json(url):
    with urllib.request.urlopen(url, timeout=60) as resp:
        return json.load(resp)


class Chain:
    def __init__(self, api):
        self.api = api.rstrip("/")

    def query(self, path):
        return get_json(self.api + INFERENCE + path)

    def time_of(self, height):
        return get_json(f"{self.api}/cosmos/base/tendermint/v1beta1/blocks/{height}")["block"]["header"]["time"]

    def start(self, epoch):
        return int(self.query(f"/epoch_group_data/{epoch}")["epoch_group_data"]["poc_start_block_height"])

    def current(self):
        latest = self.query("/epoch_info")["latest_epoch"]
        return int(latest["index"]), int(latest["poc_start_block_height"])

    def windows(self, epoch):
        """PoC and confirmation PoC windows: generation, exchange and validation of the epoch params."""
        p = self.query("/params")["params"]["epoch_params"]
        length = sum(int(p[k]) for k in ("poc_stage_duration", "poc_exchange_duration", "poc_validation_delay",
                                         "poc_validation_duration"))
        starts = [("PoC", self.start(epoch))]
        for ev in self.query(f"/confirmation_poc_events/{epoch}").get("events") or []:
            starts.append((f"cPoC/{ev['event_sequence']}", int(ev["generation_start_height"])))
        return [(f"{epoch}-{kind}", self.time_of(h)[:19] + "Z", self.time_of(h + length)[:19] + "Z")
                for kind, h in starts]


def read_loki(api, host, container, start, end):
    """Lines of a container in [start, end), oldest first. A page starts at the last time of the one before."""
    query = f'{{host="{host}",container="{container}"}}'
    at, stop, seen = int(start * 10 ** 9), int(end * 10 ** 9), set()
    while True:
        url = f"{api.rstrip('/')}/loki/api/v1/query_range?" + urllib.parse.urlencode(
            {"query": query, "start": at, "end": stop, "limit": PAGE, "direction": "forward"})
        rows = sorted((int(t), line) for s in get_json(url)["data"]["result"] for t, line in s["values"])
        fresh = [r for r in rows if r not in seen]
        for _, line in fresh:
            yield line
        if len(rows) < PAGE:
            return
        if not fresh:
            raise ValueError(f"over {PAGE} log lines at one time")
        at = rows[-1][0]
        seen = {r for r in rows if r[0] == at}


class Watch:
    def __init__(self, args):
        self.out, self.loki, self.ssh = args.out, args.loki, shlex.split(args.ssh)
        self.chain_api, self.chain = args.chain, Chain(args.chain)
        self.gateways = collections.OrderedDict(g.split("=", 1) for g in args.gateway)
        self.settle, self.keep, self.alerts = args.settle, args.keep_days, args.alertmanager.rstrip("/")
        self.ledger = os.path.join(self.out, "ledger")
        self.table = os.path.join(self.out, "epochs.tsv")
        os.makedirs(self.ledger, exist_ok=True)

    def log(self, text):
        line = f"{iso(time.time())} {text}"
        print(line, flush=True)
        with open(os.path.join(self.out, "watch.log"), "a") as f:
            f.write(line + "\n")

    def gate(self, host, command):
        done = subprocess.run([*self.ssh, host, command], stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
        if done.returncode:
            err = done.stderr.decode(errors="replace").strip().splitlines()
            raise OSError(f"{command}: {err[-1] if err else 'exit ' + str(done.returncode)}")
        return done.stdout

    def health(self):
        ok = True
        for host in self.gateways:
            try:
                self.log(f"health {host} {self.gate(host, 'health').decode().strip()}")
            except (OSError, subprocess.TimeoutExpired) as err:
                self.log(f"FAIL health {host}: {err}")
                ok = False
        return ok

    def last_done(self):
        if not os.path.exists(self.table):
            begun = [int(os.path.basename(p)[1:]) for p in glob.glob(os.path.join(self.out, "epochs", "e*"))]
            return min(begun) - 1 if begun else None
        with open(self.table, newline="") as f:
            return max((int(r["epoch"]) for r in csv.DictReader(f, delimiter="\t")), default=None)

    def span(self, epoch, folder):
        """Start and end of the epoch; its windows go to windows.tsv."""
        begin, end = (seconds(self.chain.time_of(self.chain.start(e))) for e in (epoch, epoch + 1))
        windows = self.chain.windows(epoch)
        with open(os.path.join(folder, "windows.tsv"), "w") as f:
            f.write("window\tstart_utc\tend_utc\n")
            f.writelines("\t".join(w) + "\n" for w in windows)
        return begin, end

    def snapshot(self, host, epoch, current, stamp):
        """The ledger as it is now, and the events and participants of the epoch."""
        with gzip.open(os.path.join(self.ledger, f"{host}-accounting-e{current}-{stamp}.sql.gz.part"), "wb") as f:
            f.write(self.gate(host, "ledger"))
        os.replace(f.name, f.name[:-len(".part")])
        for kind in ("events", "participants"):
            body = self.gate(host, f"{kind} {epoch}")
            if kind == "participants" and not json.loads(body).get(kind):
                raise ValueError(f"the gateway no longer has epoch {epoch}")
            with open(os.path.join(self.ledger, f"{host}-{kind}-e{epoch}-{stamp}.json"), "wb") as f:
                f.write(body)

    def hosts(self, host, epoch, folder, start, end):
        log = os.path.join(folder, f"gateway-{host}.jsonl.gz")
        lines = 0
        with gzip.open(log, "wt") as f:
            for line in read_loki(self.loki, host, self.gateways[host], start, end):
                f.write(line + "\n")
                lines += 1
        if not lines:
            raise ValueError("no gateway log in Loki")
        base = os.path.join(folder, f"hosts-{host}")
        self.tool(base, "host-behavior-analyzer/hba.py", "--log", log, "--windows",
                  os.path.join(folder, "windows.tsv"), "--to", iso(end), "--participants",
                  os.path.join(self.ledger, f"{host}-participants-e{epoch}-*.json"),
                  "--title", f"Host behavior: {host}, epoch {epoch}", "--json", base + ".json")
        with open(base + ".json") as f:
            rows = json.load(f)["requests"]
        served = sum(r["outcomes"].get(k, 0) for r in rows for k in ("served", "cache_hit"))
        return {"log_lines": lines, "requests": sum(r["requests"] for r in rows), "served": served}

    def tool(self, base, script, *args):
        """Run an analyzer; its verdict is in the exit code too, so the report file tells whether it ran."""
        report = base + ".json"
        if os.path.exists(report):
            os.remove(report)
        done = subprocess.run([sys.executable, os.path.join(HERE, "..", script), *args], capture_output=True, text=True)
        if not os.path.exists(report):
            raise ValueError(f"{os.path.basename(script)}: {(done.stderr.strip() or 'no report').splitlines()[-1]}")
        with open(base + ".md", "w") as f:
            f.write(done.stdout)

    def money(self, epoch, folder):
        """Audit the escrows of the epoch, and again those of the one before it, for any that settled late."""
        settlements = os.path.join(self.out, "settlements.jsonl")
        open(settlements, "a").close()
        problem = None
        with tempfile.TemporaryDirectory() as run:
            os.symlink(os.path.abspath(settlements), os.path.join(run, "settlements.jsonl"))
            os.symlink(os.path.abspath(os.path.join(self.out, "watch.log")), os.path.join(run, "watch.log"))
            for path in glob.glob(os.path.join(self.ledger, "*-accounting-*.sql.gz")):
                if int(re.search(r"-accounting-e(\d+)-", path)[1]) >= epoch:
                    os.symlink(os.path.abspath(path), os.path.join(run, os.path.basename(path)))
            ea = os.path.join(HERE, "..", "economic-auditor", "ea.py")
            done = subprocess.run([sys.executable, ea, "fetch", run, "--api", self.chain_api],
                                  capture_output=True, text=True)
            if done.returncode:
                problem = (done.stdout.strip() or done.stderr.strip() or "fetch failed").splitlines()[-1]
            base = os.path.join(folder, "money")
            self.tool(base, "economic-auditor/ea.py", "check", run, "--epochs", f"{epoch - 1}-{epoch}",
                      "--json", base + ".json")
        with open(base + ".json") as f:
            escrows = json.load(f)["escrows"]
        count = collections.defaultdict(collections.Counter)
        for e in escrows:
            if e["epoch"] == epoch:
                count[e["gateway"]][e["status"]] += 1
        return {h: ", ".join(f"{s} {n}" for s, n in sorted(c.items())) for h, c in count.items()}, problem

    def report(self, epoch, current, final):
        """Every part of one epoch. A part that failed is retried at the next poll, unless a newer epoch waits."""
        problems = collections.defaultdict(list)
        facts = collections.defaultdict(dict)
        folder = os.path.join(self.out, "epochs", f"e{epoch}")
        os.makedirs(folder, exist_ok=True)
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%m%d-%H%M")

        def part(host, name, call):
            try:
                return call()
            except Exception as err:  # whatever it is, the other parts and newer epochs go on
                text = str(err) if isinstance(err, (OSError, ValueError)) else f"{type(err).__name__}: {err}"
                problems[host].append(f"{name}: {text}")
                return None

        span = part("all", "chain", lambda: self.span(epoch, folder))
        for host in self.gateways:
            part(host, "snapshot", lambda: self.snapshot(host, epoch, current, stamp))
            if span:
                facts[host].update(start_utc=iso(span[0]), end_utc=iso(span[1]))
                facts[host].update(part(host, "hosts", lambda: self.hosts(host, epoch, folder, *span)) or {})
        money, problem = part("all", "money", lambda: self.money(epoch, folder)) or ({}, None)
        if problem:
            problems["all"].append(f"money: {problem}")
        for host in self.gateways:
            for text in problems["all"] + problems[host]:
                self.log(f"FAIL epoch {epoch} {host}: {text}")
        ok = not any(problems.values())
        if ok or final:
            new = not os.path.exists(self.table)
            with open(self.table, "a", newline="") as f:
                w = csv.DictWriter(f, COLUMNS, delimiter="\t", restval="", lineterminator="\n")
                if new:
                    w.writeheader()
                for host in self.gateways:
                    w.writerow(dict(facts[host], epoch=epoch, made_utc=iso(time.time()), gateway=host,
                                    money=money.get(host, "no escrows"),
                                    problems="; ".join(problems["all"] + problems[host])))
            self.log(f"epoch {epoch} reported" + ("" if ok else ", incomplete"))
        return ok

    def send(self, name, severity, alerts):
        """Post alerts, a list of (labels, annotations), to Alertmanager in one request."""
        if not self.alerts or not alerts:
            return True
        end = iso(time.time() + ALERT)
        body = [{"labels": {"alertname": name, "severity": severity, **labels}, "annotations": notes, "endsAt": end}
                for labels, notes in alerts]
        req = urllib.request.Request(self.alerts + "/api/v2/alerts", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30):
                return True
        except OSError as err:
            self.log(f"FAIL {name}: {err}")
            return False

    def sent(self, **new):
        """What Alertmanager has accepted: the day and last epoch of the summary, the last epoch told as incomplete."""
        path = os.path.join(self.out, "sent.json")
        state = {"day": "", "daily": -1, "incomplete": -1}
        if os.path.exists(path):
            with open(path) as f:
                state.update(json.load(f))
        if new:
            with open(path + ".part", "w") as f:
                json.dump({**state, **new}, f)
            os.replace(path + ".part", path)
        return state

    def rows(self, after):
        if not os.path.exists(self.table):
            return []
        with open(self.table, newline="") as f:
            return [r for r in csv.DictReader(f, delimiter="\t") if int(r["epoch"]) > after]

    def incomplete(self):
        """A warning per epoch recorded without its full report, repeated until Alertmanager accepts it."""
        rows = [r for r in self.rows(self.sent()["incomplete"]) if r["problems"]]
        if not self.alerts or not rows:
            return True
        ok = self.send("EpochWatchIncomplete", "warning", [
            ({"gateway": r["gateway"], "epoch": r["epoch"]}, {"problems": brief(r["problems"])}) for r in rows])
        if ok:
            self.sent(incomplete=int(rows[-1]["epoch"]))
        return ok

    def daily(self):
        """Once a day, a summary per gateway of the epochs reported since the one before."""
        last = self.sent()
        day = iso(time.time() - DAILY)[:10]
        if not self.alerts or day == last["day"]:
            return True
        rows = self.rows(last["daily"])
        ok = self.send("EpochWatchDaily", "info", [
            ({"gateway": h, "day": day}, self.summary([r for r in rows if r["gateway"] == h])) for h in self.gateways])
        if ok:
            self.sent(day=day, daily=max([last["daily"]] + [int(r["epoch"]) for r in rows]))
        return ok

    def summary(self, rows):
        """Facts of the summary; one without data is left out, so it does not read as a zero."""
        epochs = [int(r["epoch"]) for r in rows]
        requests, served = (sum(int(r[k] or 0) for r in rows) for k in ("requests", "served"))
        failed, escrows = 0, collections.Counter()
        for r in rows:
            for status, n in re.findall(r"([A-Z]+) (\d+)", r["money"]):
                escrows[status] += int(n)
            path = os.path.join(self.out, "epochs", f"e{r['epoch']}", f"hosts-{r['gateway']}.json")
            if os.path.exists(path):
                with open(path) as f:
                    failed += sum(n for q in json.load(f)["requests"] if q["window"] == "outside"
                                  for k, n in q["outcomes"].items() if k.startswith("failed"))
        notes = {"epochs": f"{min(epochs)}-{max(epochs)}" if epochs else "none", "epochs_total": len(epochs),
                 "reported": sum(not r["problems"] for r in rows)}
        if any(r["requests"] for r in rows):
            notes.update(requests=requests, failed_outside=failed)
        if requests:
            notes["served_percent"] = f"{100 * served / requests:.1f}"
        if escrows:
            notes.update(escrows=sum(escrows.values()), escrows_bad=escrows["FAIL"],
                         escrows_open=escrows["PENDING"] + escrows["INCONCLUSIVE"])
        return {k: str(v) for k, v in notes.items()}

    def prune(self):
        """Raw logs, dumps and settlements go after the keep time; the reports and epochs.tsv stay."""
        old = time.time() - self.keep * 86400
        for path in glob.glob(os.path.join(self.ledger, "*")) + glob.glob(os.path.join(self.out, "epochs/*/*.gz")):
            if os.path.getmtime(path) < old:
                os.remove(path)
        path = os.path.join(self.out, "settlements.jsonl")
        if os.path.exists(path):
            with open(path) as f:
                rows = f.readlines()
            kept = [r for r in rows if seconds(json.loads(r)["read_at"]) >= old]
            if len(kept) < len(rows):
                with open(path + ".part", "w") as f:
                    f.writelines(kept)
                os.replace(path + ".part", path)

    def poll(self):
        ok = self.health()
        try:
            ok = self.epochs() and ok
        except (OSError, ValueError, KeyError) as err:
            self.log(f"FAIL {type(err).__name__}: {err}")
            ok = False
        ok = self.incomplete() and ok
        ok = self.daily() and ok
        self.prune()
        return 0 if ok else 1

    def epochs(self):
        ok = True
        current, start = self.chain.current()
        newest = current - 1
        if time.time() < seconds(self.chain.time_of(start)) + self.settle:
            newest -= 1
        last = self.last_done()
        for epoch in range(newest if last is None else last + 1, newest + 1):
            ok = self.report(epoch, current, final=epoch < newest) and ok
        return ok


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("gateway", nargs="+", help="host=container, the names in the Loki labels; the host is the SSH name")
    ap.add_argument("--out", required=True, help="folder of the reports and the collected data")
    ap.add_argument("--chain", required=True, help="chain REST API, e.g. https://node0.gonka-dev.net/chain-api")
    ap.add_argument("--loki", default="http://127.0.0.1:3100")
    ap.add_argument("--ssh", default="ssh -o BatchMode=yes -o ConnectTimeout=10", help="SSH command of the gate key")
    ap.add_argument("--alertmanager", default="", help="Alertmanager URL for the daily summary; empty sends nothing")
    ap.add_argument("--settle", type=int, default=2700, help="seconds after an epoch ends before its report")
    ap.add_argument("--keep-days", type=float, default=14, help="days to keep raw logs, dumps and settlements")
    return Watch(ap.parse_args(argv)).poll()


if __name__ == "__main__":
    sys.exit(main())
