#!/usr/bin/env python3
"""Build comparison: two samples of one stand side by side, with the conditions of each.

A sample is the Host Behavior Analyzer output of a gateway, and optionally its Economic Auditor
report and health lines. See README.md.
"""
import argparse
import collections
import datetime
import json
import re
import sys

WINDOWS = ("outside", "PoC", "cPoC")
HEALTH = re.compile(r"^(?P<time>\S+) health (?P<host>\S+) restarts/started/status=\S+ (?P<started>\S+) .*"
                    r"\| rss (?P<rss>\d+)MiB(?: \| rejections (?P<rej>[^|]*))?")
CHECKS = {"balance": "reserved = spent + refunded", "chain": "spent = work on chain",
          "nonces": "nonce count = nonce on chain", "refund": "refund = remainder on chain"}
ADDITIVE = ("sent", "completed", "requests", "requests_with_attempts", "more_than_one_attempt", "attempts",
            "failures_to_client", "assigned_nonces", "misses", "invalid", "timeouts_applied")
SINGLE = ("first_token_p50_s", "first_token_p95_s", "total_p50_s", "total_p95_s", "first_token_p50_ms",
          "first_token_p95_ms")


def instant(text):
    return datetime.datetime.fromisoformat(text[:19]).replace(tzinfo=datetime.timezone.utc)


def since(text, start):
    try:
        return instant(text) >= start
    except ValueError:
        return False


def merge(rows, key):
    """Rows summed by key. A percentile is kept only where the key has one row."""
    out = collections.OrderedDict()
    for r in rows:
        acc = out.setdefault(tuple(r[k] for k in key), {"rows": 0, "refusals": collections.Counter(),
                                                         "outcomes": collections.Counter(), "attempt_sum": 0.0})
        acc["rows"] += 1
        for f in ADDITIVE:
            if f in r:
                acc[f] = acc.get(f, 0) + (r[f] or 0)
        for f in ("refusals", "outcomes"):
            acc[f].update(r.get(f) or {})
        if r.get("attempts_per_request") is not None:
            acc["attempt_sum"] += r["attempts_per_request"] * r["requests_with_attempts"]
        for f in SINGLE:
            if f in r:
                acc[f] = r[f] if acc["rows"] == 1 else None
        if "longest_pause_ms" in r and r["longest_pause_ms"] is not None:
            acc["longest_pause_ms"] = max(acc.get("longest_pause_ms") or 0, r["longest_pause_ms"])
    return out


def read_health(path, host):
    lines = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = HEALTH.match(line)
            if m and (not host or m["host"] == host):
                rej = sum(int(float(part.split()[-1])) for part in (m["rej"] or "").split(";")
                          if part.strip() not in ("", "none"))
                lines.append((m["time"], m["started"], int(m["rss"]), rej))
    return lines


class Sample:
    def __init__(self, label, node, limit, hba, ea=None, gateway=None, health=None):
        self.label, self.node, self.limit, self.hba, self.gateway = label, node, limit, hba, gateway
        if "epochs" not in hba:
            raise SystemExit(f"{label}: the analyzer output has no epochs; make it again with the current hba.py")
        self.epochs = hba["epochs"]
        self.start, self.end = self.epochs[0][1], self.epochs[-1][2]
        self.seconds = (instant(self.end) - instant(self.start)).total_seconds()
        self.escrows = None
        if ea is not None:
            epochs = {e[0] for e in self.epochs}
            self.escrows = [e for e in ea["escrows"]
                            if (not gateway or e["gateway"] == gateway) and e["epoch"] in epochs]
        self.health = health

    def rate(self, table, field):
        per_model = collections.Counter()
        for r in self.hba[table]:
            per_model[r["model"]] += r[field]
        return {m: n / self.seconds for m, n in per_model.items() if n}

    def hosts(self):
        """Hosts that won an attempt, per model, outside and inside PoC windows."""
        out = collections.defaultdict(lambda: {"outside": set(), "windows": set()})
        for r in self.hba["hosts"]:
            if (r["outcomes"] or {}).get("won"):
                out[r["model"]]["outside" if r["window"] == "outside" else "windows"].add(r["host"])
        return out

    def money(self):
        if self.escrows is None:
            return None
        rows = {}
        for check in CHECKS:
            statuses = collections.Counter(e[check]["status"] for e in self.escrows)
            diff = sum(abs(e[check].get("difference", 0)) for e in self.escrows if e[check]["status"] == "FAIL")
            rows[check] = {"statuses": dict(statuses), "difference": diff}
        return {"escrows": len(self.escrows), "builds": sorted({e["build"] for e in self.escrows}), "checks": rows}

    def process(self):
        if not self.health:
            return None
        start, end = instant(self.start), instant(self.end)
        inside = [h for h in self.health if start <= instant(h[0]) <= end]
        if not inside:
            return {"lines": 0, "restarts": None, "rss_first_mib": None, "rss_max_mib": None, "limiter_refusals": None}
        # A process that started inside the sample counts from zero, an older one from its last line before it.
        before = [h[3] for h in self.health if instant(h[0]) < start and h[1] == inside[0][1]]
        refusals, last, process = 0, 0, None
        for _, started, _, rej in inside:
            if started != process:
                process = started
                last = 0 if since(started, start) else (before[-1] if before else rej)
            refusals += rej - last if rej >= last else rej
            last = rej
        restarts = len({h[1] for h in inside}) - 1 + since(inside[0][1], start)
        return {"lines": len(inside), "restarts": restarts,
                "rss_first_mib": inside[0][2], "rss_max_mib": max(h[2] for h in inside),
                "limiter_refusals": refusals}


def share(part, whole):
    return None if not whole else part / whole


def pct(v):
    return "—" if v is None else f"{100 * v:.1f} %"


def num(v, digits=2):
    if v is None:
        return "—"
    return f"{v:.{digits}f}" if isinstance(v, float) else str(v)


def signed(v):
    text = f"{v:+.1f}"
    return "0.0" if text in ("+0.0", "-0.0") else text


def points(a, b):
    return "—" if a is None or b is None else signed(100 * (b - a))


def pair(a, b, digits=2):
    return f"{num(a, digits)} / {num(b, digits)}"


def conditions(a, b):
    rows = [("Build", a.label, b.label), ("Node", a.node, b.node), ("Admission limit", a.limit, b.limit)]
    rows.append(("Epochs", *(f"{s.epochs[0][0]} to {s.epochs[-1][0]}" for s in (a, b))))
    rows.append(("Time, UTC", *(f"{s.start} to {s.end}" for s in (a, b))))
    out = [{"condition": n, "a": str(x), "b": str(y), "same": "yes" if str(x) == str(y) else "no"} for n, x, y in rows]
    for name, table, field in (("gateway log", "requests", "requests"), ("client records", "client", "sent")):
        ra, rb = a.rate(table, field), b.rate(table, field)
        for model in sorted(set(ra) | set(rb)):
            x, y = ra.get(model), rb.get(model)
            delta = f"{signed(100 * (y - x) / x)} %" if x and y is not None else "—"
            out.append({"condition": f"Request rate, {name}, {model}, 1/s", "a": num(x, 3), "b": num(y, 3),
                        "same": delta})
    ha, hb = a.hosts(), b.hosts()
    for model in sorted(set(ha) | set(hb)):
        for where, title in (("outside", "outside PoC windows"), ("windows", "in PoC windows")):
            x, y = sorted(ha[model][where]), sorted(hb[model][where])
            out.append({"condition": f"Hosts that served {model}, {title}", "a": ", ".join(x) or "none",
                        "b": ", ".join(y) or "none", "same": "yes" if x == y else "no"})
    return out


def overlap(a, b):
    lo, hi = max(instant(a.start), instant(b.start)), min(instant(a.end), instant(b.end))
    common = max((hi - lo).total_seconds(), 0)
    if common == 0:
        return "The samples do not overlap in time: before and after."
    return f"The samples overlap for {common / 3600:.1f} h of {max(a.seconds, b.seconds) / 3600:.1f} h."


def side_by_side(a_rows, b_rows, key):
    ma, mb = merge(a_rows, key), merge(b_rows, key)
    rank = lambda k: [f"~{WINDOWS.index(x)}" if x in WINDOWS else str(x) for x in k]  # noqa: E731
    return [(k, ma.get(k) or empty(), mb.get(k) or empty()) for k in sorted(set(ma) | set(mb), key=rank)]


def empty():
    return {"rows": 0, "refusals": collections.Counter(), "outcomes": collections.Counter(), "attempt_sum": 0.0}


def compare(a, b):
    doc = {"a": a.label, "b": b.label, "conditions": conditions(a, b), "time": overlap(a, b)}
    doc["differences"] = [f"{c['condition']}: {c['a']} and {c['b']}" for c in doc["conditions"]
                          if c["same"] == "no" and c["condition"] != "Build"]

    def sbs(table, key):
        return side_by_side(a.hba[table], b.hba[table], key)

    doc["client"], doc["refusals"] = [], []
    streams = [{r["gateway"] for r in s.hba["client"]} for s in (a, b)]
    for s in (a, b):
        for r in s.hba["client"]:
            r["stream"] = r["gateway"] if streams[0] == streams[1] and len(streams[0]) > 1 else "all"
    for (stream, model, window), x, y in sbs("client", ("stream", "model", "window")):
        sa, sb = share(x.get("completed", 0), x.get("sent")), share(y.get("completed", 0), y.get("sent"))
        doc["client"].append({"stream": stream, "model": model, "window": window, "sent": [x.get("sent", 0), y.get("sent", 0)],
                              "completed_share": [sa, sb],
                              "first_token_s": [[s.get("first_token_p50_s"), s.get("first_token_p95_s")] for s in (x, y)],
                              "total_s": [[s.get("total_p50_s"), s.get("total_p95_s")] for s in (x, y)]})
        for reason in sorted(set(x["refusals"]) | set(y["refusals"]), key=lambda r: (-max(x["refusals"][r], y["refusals"][r]), r)):
            doc["refusals"].append({"stream": stream, "model": model, "window": window, "refusal": reason,
                                    "count": [x["refusals"][reason], y["refusals"][reason]]})

    doc["requests"] = []
    for (model, window), x, y in sbs("requests", ("model", "window")):
        row = {"model": model, "window": window, "requests": [x.get("requests", 0), y.get("requests", 0)]}
        row["served_share"] = [share(s["outcomes"]["served"], s.get("requests")) for s in (x, y)]
        row["attempts_per_request"] = [share(s["attempt_sum"], s.get("requests_with_attempts")) for s in (x, y)]
        row["more_than_one_attempt"] = [share(s.get("more_than_one_attempt", 0), s.get("requests_with_attempts"))
                                        for s in (x, y)]
        doc["requests"].append(row)

    doc["hosts"] = []
    for (host, model, window), x, y in sbs("hosts", ("host", "model", "window")):
        doc["hosts"].append({"host": host, "model": model, "window": window,
                             "attempts": [x.get("attempts", 0), y.get("attempts", 0)],
                             "won_share": [share(s["outcomes"]["won"], s.get("attempts")) for s in (x, y)],
                             "empty_stream": [s["outcomes"]["empty_stream"] for s in (x, y)],
                             "failures_to_client": [s.get("failures_to_client", 0) for s in (x, y)],
                             "longest_pause_ms": [s.get("longest_pause_ms") for s in (x, y)]})

    doc["hosts_per_epoch"] = []
    for (host, model), x, y in sbs("hosts_per_epoch", ("host", "model")):
        doc["hosts_per_epoch"].append({"host": host, "model": model,
                                       **{f: [x.get(f, 0), y.get(f, 0)] for f in ("assigned_nonces", "misses", "invalid")}})

    doc["quarantine"] = []
    qa, qb = (collections.defaultdict(list) for _ in range(2))
    for side, acc in ((a, qa), (b, qb)):
        for r in side.hba["quarantine"]:
            acc[(r["model"], r["mechanism"])].append(r)
    for key in sorted(set(qa) | set(qb)):
        row = {"model": key[0], "mechanism": key[1], "events": [len(qa[key]), len(qb[key])]}
        row["applied"] = [sum(1 for r in q[key] if r["applied"] == "yes") for q in (qa, qb)]
        row["seconds"] = [round(sum(r["duration_s"] or 0 for r in q[key]), 1) for q in (qa, qb)]
        row["statuses"] = [dict(collections.Counter(r["status"] for r in q[key])) for q in (qa, qb)]
        doc["quarantine"].append(row)

    doc["money"] = [a.money(), b.money()]
    doc["process"] = [a.process(), b.process()]
    return doc


def counts(d):
    return ", ".join(f"{k} {v}" for k, v in sorted(d.items())) or "—"


def markdown(doc, title):
    a, b = doc["a"], doc["b"]
    out = [f"# {title}", "", f"A is `{a}`, B is `{b}`. Values are A / B. No threshold: the difference with numbers.",
           "", "## Conditions", "", doc["time"], "", f"| Condition | A: {a} | B: {b} | Same, or B − A |", "|---|---|---|---|"]
    out += [f"| {c['condition']} | {c['a']} | {c['b']} | {c['same']} |" for c in doc["conditions"]]
    out += [""]
    if doc["differences"]:
        out += ["The conditions differ, so a difference below is not put on the build alone:", ""]
        out += [f"- {d}" for d in doc["differences"]] + [""]
    else:
        out += ["Node, admission limit, epochs, time and hosts are the same on both sides.", ""]
    if doc["client"]:
        out += ["## Client", "", "| Stream | Model | Window | Sent | Completed | B − A, points "
                "| First token, s: p50, p95 | Total, s: p50, p95 |", "|---|---|---|---|---|---|---|---|"]
        for r in doc["client"]:
            ft, tot = r["first_token_s"], r["total_s"]
            out.append(f"| {r['stream']} | {r['model']} | {r['window']} | {pair(*r['sent'])} | "
                       f"{pct(r['completed_share'][0])} / "
                       f"{pct(r['completed_share'][1])} | {points(*r['completed_share'])} | "
                       f"{pair(ft[0][0], ft[1][0])}, {pair(ft[0][1], ft[1][1])} | "
                       f"{pair(tot[0][0], tot[1][0], 1)}, {pair(tot[0][1], tot[1][1], 1)} |")
        out += [""]
        if doc["refusals"]:
            out += ["| Stream | Model | Window | Refusal | Count |", "|---|---|---|---|---|"]
            out += [f"| {r['stream']} | {r['model']} | {r['window']} | {r['refusal'].replace('|', '/')} | "
                    f"{pair(*r['count'])} |"
                    for r in doc["refusals"]]
            out += [""]
    out += ["## Requests in the gateway log", "", "| Model | Window | Requests | Served | B − A, points "
            "| Attempts per request | More than one attempt |", "|---|---|---|---|---|---|---|"]
    for r in doc["requests"]:
        out.append(f"| {r['model']} | {r['window']} | {pair(*r['requests'])} | {pct(r['served_share'][0])} / "
                   f"{pct(r['served_share'][1])} | {points(*r['served_share'])} | "
                   f"{pair(*r['attempts_per_request'], 3)} | {pct(r['more_than_one_attempt'][0])} / "
                   f"{pct(r['more_than_one_attempt'][1])} |")
    out += ["", "## Hosts", "", "| Host | Model | Window | Attempts | Won | B − A, points | Empty answers "
            "| Failures to the client | Longest pause, ms |", "|---|---|---|---|---|---|---|---|---|"]
    for r in doc["hosts"]:
        out.append(f"| {r['host']} | {r['model']} | {r['window']} | {pair(*r['attempts'])} | "
                   f"{pct(r['won_share'][0])} / {pct(r['won_share'][1])} | {points(*r['won_share'])} | "
                   f"{pair(*r['empty_stream'])} | {pair(*r['failures_to_client'])} | {pair(*r['longest_pause_ms'])} |")
    if doc["hosts_per_epoch"]:
        out += ["", "## Hosts per epoch", "", "| Host | Model | Assigned nonces | Misses | Invalid |", "|---|---|---|---|---|"]
        out += [f"| {r['host']} | {r['model']} | {pair(*r['assigned_nonces'])} | {pair(*r['misses'])} | "
                f"{pair(*r['invalid'])} |" for r in doc["hosts_per_epoch"]]
    out += ["", "## Quarantine", ""]
    if doc["quarantine"]:
        out += ["| Model | Mechanism | Events | Applied | Held, s | Statuses |", "|---|---|---|---|---|---|"]
        out += [f"| {r['model']} | {r['mechanism']} | {pair(*r['events'])} | {pair(*r['applied'])} | "
                f"{pair(*r['seconds'], 1)} | {counts(r['statuses'][0])} / {counts(r['statuses'][1])} |"
                for r in doc["quarantine"]]
    else:
        out += ["No quarantine event on either side."]
    out += ["", "## Money", ""]
    if any(doc["money"]):
        out += ["| Check | A | B |", "|---|---|---|"]
        def cell(m, c):
            if m is None:
                return "not given"
            return f"{counts(m['checks'][c]['statuses'])}; difference {m['checks'][c]['difference']}"

        out.append("| Escrows | " + " | ".join("not given" if m is None else f"{m['escrows']}, builds "
                                                 f"{', '.join(m['builds']) or 'none'}" for m in doc["money"]) + " |")
        out += [f"| {name} | {cell(doc['money'][0], c)} | {cell(doc['money'][1], c)} |" for c, name in CHECKS.items()]
    else:
        out += ["`SKIP`: no Economic Auditor report was given."]
    out += ["", "## Gateway process", ""]
    if any(doc["process"]):
        out += ["| | A | B |", "|---|---|---|"]
        for field, name in (("lines", "Health lines"), ("restarts", "Restarts"), ("rss_first_mib", "RSS at the start, MiB"),
                            ("rss_max_mib", "RSS at most, MiB"), ("limiter_refusals", "Limiter refusals")):
            out.append(f"| {name} | " + " | ".join("not given" if p is None else num(p[field]) for p in doc["process"]) + " |")
    else:
        out += ["`SKIP`: no health lines were given."]
    return "\n".join(out) + "\n"


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for side, role in (("a", "the baseline sample"), ("b", "the sample under test")):
        ap.add_argument(f"--{side}", required=True, metavar="BUILD", help=f"build of {role}")
        ap.add_argument(f"--{side}-node", required=True, help="node its gateway ran on")
        ap.add_argument(f"--{side}-limit", required=True, help="admission limit of its gateway")
        ap.add_argument(f"--{side}-hba", required=True, help="hba.py --json output; --by run keeps the percentiles")
        ap.add_argument(f"--{side}-ea", help="ea.py check --json report")
        ap.add_argument(f"--{side}-gateway", help="host name of its gateway in the report and the health lines")
        ap.add_argument(f"--{side}-health", help="snapshots.sh log with the health lines")
    ap.add_argument("--title", default="Build comparison")
    ap.add_argument("--json", help="write the tables as JSON here")
    args = vars(ap.parse_args(argv))
    samples = []
    for side in ("a", "b"):
        gateway = args[f"{side}_gateway"]
        health = read_health(args[f"{side}_health"], gateway) if args[f"{side}_health"] else None
        samples.append(Sample(args[side], args[f"{side}_node"], args[f"{side}_limit"], load(args[f"{side}_hba"]),
                              load(args[f"{side}_ea"]) if args[f"{side}_ea"] else None, gateway, health))
    doc = compare(*samples)
    if args["json"]:
        with open(args["json"], "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1)
    sys.stdout.write(markdown(doc, args["title"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
