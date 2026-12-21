#!/usr/bin/env python3
"""Host Behavior Analyzer: per epoch of a run, what the client got and what each host did.

Reads a gateway log, the PoC and confirmation PoC windows, and optionally the load.py
client records, the participants of the gateway stats API and the quarantine settings.
See README.md.
"""
import argparse
import bisect
import collections
import datetime
import glob
import gzip
import json
import math
import sys

KINDS = ("outside", "PoC", "cPoC")
HOST_FAULTS = (
    "empty content stream",
    "every attempt failed",
    "winner failed after streaming started",
    "host stopped before the answer finished",
)
DEFAULTS = {
    "host_cutoff_ms": 5000,
    "host_cutoff_max_ms": 60000,
    "perf_consecutive_fail_threshold": 5,
    "perf_failure_rate_threshold": 0.15,
    "perf_failure_rate_min_volume": 20,
    "perf_ejection_base_seconds": 30,
    "perf_ejection_max_seconds": 60,
    "perf_max_ejection_fraction": 0.5,
    "perf_min_available_hosts": 4,
}
CUTOFF_MULTIPLIER = 1.6
CUTOFF_JITTER = 0.2
CUTOFF_REASONS = ("consecutive_transport_faults", "half_open_probe_failed")
RESET_SLACK = 1.0  # the reset writes the return lines just before its own line
EPSILON = 1e-6


def second(t):
    return t[:19] + "Z"


def instant(t):
    head, _, frac = t.rstrip("Z").partition(".")
    base = datetime.datetime.fromisoformat(head).replace(tzinfo=datetime.timezone.utc)
    return base.timestamp() + (float("0." + frac[:9]) if frac else 0.0)


def stamp(t):
    head, _, frac = t.rstrip("Z").partition(".")
    return f"{head}.{(frac + '000')[:3]}Z"


def pct(values, p):
    v = sorted(values)
    return v[min(len(v) - 1, int(round(p / 100 * (len(v) - 1))))] if v else None


class Calendar:
    """Epochs start at their PoC start; the last one ends at `end`."""

    def __init__(self, windows, end):
        self.windows = windows
        starts = sorted((s, e) for e, kind, s, _ in windows if kind == "PoC")
        if not starts:
            raise ValueError("no PoC window")
        self.epochs = []
        for i, (start, epoch) in enumerate(starts):
            stop = starts[i + 1][0] if i + 1 < len(starts) else end
            self.epochs.append((epoch, start, stop))
        self.start, self.end = self.epochs[0][1], self.epochs[-1][2]

    def place(self, t):
        for epoch, lo, hi in self.epochs:
            if lo <= t < hi:
                for e, kind, s, f in self.windows:
                    if s <= t < f:
                        return epoch, kind
                return epoch, "outside"
        return None


def load_windows(path):
    rows = []
    with open(path) as fh:
        head = fh.readline().rstrip("\n").split("\t")
        iw, i_s, i_e = head.index("window"), head.index("start_utc"), head.index("end_utc")
        for line in fh:
            f = line.rstrip("\n").split("\t")
            if len(f) <= max(iw, i_s, i_e):
                continue
            epoch, _, kind = f[iw].partition("-")
            kind = kind.split("/")[0]
            if kind not in ("PoC", "cPoC"):
                raise ValueError(f"{path}: unknown window {f[iw]}")
            rows.append((int(epoch), kind, f[i_s], f[i_e]))
    return rows


def read_log(path, stats):
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt", errors="replace") as fh:
        try:
            for line in fh:
                if not line.startswith("{"):
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                stats["lines"] += 1
                yield d
        except EOFError:
            stats["truncated"] = True


class Analysis:
    def __init__(self, cal, settings=None):
        self.cal = cal
        self.settings = settings
        self.log = {"lines": 0, "truncated": False, "first": None, "last": None}
        self.requests = {}
        self.models = {}
        self.attempts = []
        self.sent = None
        self.events = []
        self.returns = collections.defaultdict(list)
        self.resets = []
        self.participants = {}
        self.skipped = []
        self.client = []

    def read_gateway_log(self, path):
        for d in read_log(path, self.log):
            t = d.get("time", "")
            if not t:
                continue
            self.log["first"] = self.log["first"] or t
            self.log["last"] = t
            msg = d.get("msg")
            place = self.cal.place(second(t))
            if msg == "request finished":
                self.models[d.get("request")] = d.get("model") or "unknown"
                if place:
                    self.requests[d.get("request")] = (d.get("model") or "unknown", place,
                                                       d.get("outcome"), d.get("error"))
            elif msg == "attempt finished":
                if place:
                    self.attempts.append((t, place, d.get("request"), d.get("host"), d.get("terminal"),
                                          d.get("first_token_ms"), d.get("max_gap_ms"), d.get("attempt_ms")))
            elif msg in ("host cut off after transport faults", "host withheld from routing"):
                if self.cal.start <= second(t) < self.cal.end:
                    self.events.append(dict(d))
            elif msg == "host back after its cut-off":
                self.returns[("cut-off", d.get("host"), d.get("model"))].append(t)
            elif msg == "host back in routing":
                self.returns[("ejection", d.get("host"), d.get("model"))].append(t)
            elif msg == "host stats reset at epoch":
                self.resets.append(instant(t))

    def read_participants(self, paths):
        for path in paths:
            try:
                with open(path) as fh:
                    doc = json.load(fh)
                rows = doc.get("participants") or []
            except (OSError, ValueError, AttributeError) as err:
                self.skipped.append(path)
                print(f"skipped {path}: {err}", file=sys.stderr)
                continue
            for p in rows:
                key = (doc.get("epoch_index"), p.get("participant", "")[-8:], p.get("model"))
                old = self.participants.get(key)
                if old is None or (p.get("updated_at") or "") >= (old.get("updated_at") or ""):
                    self.participants[key] = p

    def read_client(self, paths, target):
        seen = set()
        for path in paths:
            with open(path) as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    r = json.loads(line)
                    if target and target not in r.get("target", ""):
                        continue
                    k = (r.get("target"), r.get("model"), r.get("n"), r.get("sent_at"))
                    if k in seen:
                        continue
                    seen.add(k)
                    place = self.cal.place(second(r.get("sent_at", "")))
                    if place:
                        self.client.append((place, r))

    def group(self, place, by_run):
        return ("all", place[1]) if by_run else place

    def client_rows(self, by_run=False):
        acc = collections.defaultdict(list)
        for place, r in self.client:
            acc[(r.get("target"), r.get("model")) + self.group(place, by_run)].append(r)
        rows = []
        for (target, model, epoch, kind), rs in sorted(acc.items(), key=sort_key):
            ok = [r for r in rs if r.get("status") == 200 and "error" not in r]
            refusals = collections.Counter(refusal(r) for r in rs if "error" in r)
            ft = [r["first_token_s"] for r in ok if r.get("first_token_s") is not None]
            tot = [r["total_s"] for r in ok if r.get("total_s") is not None]
            rows.append({"gateway": target, "model": model, "epoch": epoch, "window": kind, "sent": len(rs),
                         "completed": len(ok), "completed_share": len(ok) / len(rs),
                         "first_token_p50_s": pct(ft, 50), "first_token_p95_s": pct(ft, 95),
                         "total_p50_s": pct(tot, 50), "total_p95_s": pct(tot, 95),
                         "refusals": dict(refusals.most_common())})
        return rows

    def model_of(self, request, place):
        r = self.requests.get(request)
        return (r[0], r[1]) if r else (self.models.get(request, "unknown"), place)

    def request_rows(self, by_run=False):
        outcomes = collections.defaultdict(collections.Counter)
        per_request = collections.defaultdict(collections.Counter)
        for model, place, outcome, _ in self.requests.values():
            outcomes[(model,) + self.group(place, by_run)][outcome] += 1
        for t, place, request, *_ in self.attempts:
            model, rplace = self.model_of(request, place)
            per_request[(model,) + self.group(rplace, by_run)][request] += 1
        rows = []
        for key in sorted(set(outcomes) | set(per_request), key=sort_key):
            counts = per_request[key]
            n = len(counts)
            rows.append({"model": key[0], "epoch": key[1], "window": key[2],
                         "requests": sum(outcomes[key].values()), "outcomes": dict(outcomes[key].most_common()),
                         "requests_with_attempts": n,
                         "attempts_per_request": sum(counts.values()) / n if n else None,
                         "more_than_one_attempt": sum(1 for v in counts.values() if v > 1)})
        return rows

    def host_rows(self, by_run=False):
        acc = {}
        last = {}
        for row in sorted(self.attempts, key=lambda a: instant(a[0])):
            t, place, request, host, terminal, first_token, gap, _ = row
            model, _ = self.model_of(request, place)
            key = (host, model) + self.group(place, by_run)
            a = acc.setdefault(key, {"terminals": collections.Counter(), "first": [], "gap": None, "to_client": 0})
            a["terminals"][terminal] += 1
            if first_token is not None:
                a["first"].append(first_token)
            if gap is not None:
                a["gap"] = gap if a["gap"] is None else max(a["gap"], gap)
            last[request] = host
        for request, (model, place, outcome, error) in self.requests.items():
            if (outcome or "").startswith("failed") and error in HOST_FAULTS and request in last:
                key = (last[request], model) + self.group(place, by_run)
                acc.setdefault(key, {"terminals": collections.Counter(), "first": [], "gap": None,
                                     "to_client": 0})["to_client"] += 1
        rows = []
        for key in sorted(acc, key=sort_key):
            a = acc[key]
            rows.append({"host": key[0], "model": key[1], "epoch": key[2], "window": key[3],
                         "attempts": sum(a["terminals"].values()), "outcomes": dict(a["terminals"].most_common()),
                         "first_token_p50_ms": pct(a["first"], 50), "first_token_p95_ms": pct(a["first"], 95),
                         "longest_pause_ms": a["gap"], "failures_to_client": a["to_client"]})
        return rows

    def protocol_rows(self, by_run=False):
        acc = collections.defaultdict(collections.Counter)
        for (epoch, host, model), p in self.participants.items():
            if not (self.cal.epochs[0][0] <= epoch <= self.cal.epochs[-1][0]):
                continue
            c = acc[(host, model, "all" if by_run else epoch)]
            for field in ("assigned_nonces", "protocol_misses", "protocol_invalid", "timeouts_applied"):
                c[field] += p.get(field) or 0
        return [{"host": k[0], "model": k[1], "epoch": k[2], "assigned_nonces": c["assigned_nonces"],
                 "misses": c["protocol_misses"], "invalid": c["protocol_invalid"],
                 "timeouts_applied": c["timeouts_applied"]} for k, c in sorted(acc.items(), key=sort_key)]

    def routing(self):
        """Launch times per host and model, and the hosts each model had in each epoch."""
        if self.sent is None:
            launches = collections.defaultdict(list)
            hosts = collections.defaultdict(set)
            for t, place, request, host, *_, took in self.attempts:
                model, _ = self.model_of(request, place)
                hosts[(model, place[0])].add(host)
                if took is not None:
                    launches[(host, model)].append(instant(t) - took / 1000)
            for v in launches.values():
                v.sort()
            self.sent = (launches, hosts)
        return self.sent

    def quarantine_rows(self):
        launches, hosts = self.routing()
        rows = []
        for ev in sorted(self.events, key=lambda d: instant(d["time"])):
            mech = "cut-off" if ev["msg"].startswith("host cut off") else "ejection"
            hold = ev.get("cut_off_for_ms") if mech == "cut-off" else ev.get("withheld_for_ms")
            start = instant(ev["time"])
            back = next((b for b in self.returns[(mech, ev.get("host"), ev.get("model"))]
                         if instant(b) >= start), None)
            reset = None if hold is None else next(
                (r for r in self.resets if start < r <= start + hold / 1000), None)
            problems = check_event(mech, ev, hold, back, reset,
                                   settings_for(self.settings or DEFAULTS, ev.get("model")))
            if self.settings is None:
                status = "SKIP"
                note = "settings not captured; " + ("follows the defaults" if not problems
                                                    else "differs from the defaults: " + "; ".join(problems))
            else:
                status = "FAIL" if problems else "PASS"
                note = "; ".join(problems)
            if reset is not None:
                note = (note + "; " if note else "") + "ended by the epoch reset"
            stop = reset if reset is not None else None if hold is None else start + hold / 1000
            end = None if stop is None else stamp(datetime.datetime.fromtimestamp(
                stop, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f"))
            place = self.cal.place(second(ev["time"]))
            s = settings_for(self.settings or DEFAULTS, ev.get("model"))
            pool = len(hosts.get((ev.get("model"), place[0] if place else None), ()))
            sent = None
            if stop is not None:
                times = launches.get((ev.get("host"), ev.get("model")), [])
                sent = bisect.bisect_left(times, stop) - bisect.bisect_left(times, start)
            if mech == "cut-off":
                applied = "yes"
            elif max(0, min(int(s["perf_max_ejection_fraction"] * pool), pool - s["perf_min_available_hosts"])) == 0:
                applied = f"no: the pool cap leaves all {pool} hosts in routing"
            else:
                applied = "no: attempts sent during the hold" if sent else "yes"
            rows.append({"host": ev.get("host"), "model": ev.get("model"), "epoch": place[0] if place else None,
                         "window": place[1] if place else None, "mechanism": mech, "reason": ev.get("reason"),
                         "count": ev.get("backoff_count") if mech == "cut-off" else ev.get("ejection_count"),
                         "start": stamp(ev["time"]), "end": end,
                         "duration_s": None if stop is None else round(stop - start, 3),
                         "back": stamp(back) if back else None, "hosts_of_model": pool,
                         "sent_during": sent, "applied": applied, "status": status, "note": note})
        return rows


def settings_for(settings, model):
    s = dict(DEFAULTS)
    s.update({k: v for k, v in settings.items() if k != "models"})
    s.update((settings.get("models") or {}).get(model) or {})
    return s


def check_event(mech, ev, hold, back, reset, s):
    problems = []
    if hold is None:
        return ["no duration in the line"]
    if mech == "ejection":
        reason = ev.get("reason")
        if reason == "consecutive_failures":
            if (ev.get("consecutive_failures") or 0) < s["perf_consecutive_fail_threshold"]:
                problems.append(f"consecutive failures {ev.get('consecutive_failures')} "
                                f"< {s['perf_consecutive_fail_threshold']}")
        elif reason == "failure_rate":
            if (ev.get("failure_volume") or 0) < s["perf_failure_rate_min_volume"]:
                problems.append(f"volume {ev.get('failure_volume'):.1f} < {s['perf_failure_rate_min_volume']}")
            if (ev.get("failure_rate") or 0) < s["perf_failure_rate_threshold"]:
                problems.append(f"rate {ev.get('failure_rate'):.3f} < {s['perf_failure_rate_threshold']}")
        else:
            problems.append(f"unknown reason {reason}")
        count = ev.get("ejection_count") or 0
        expected = min(s["perf_ejection_base_seconds"] * count, s["perf_ejection_max_seconds"]) * 1000
        if abs(hold - expected) > EPSILON:
            problems.append(f"withheld {hold} ms, rule {expected:.0f} ms")
    else:
        if ev.get("reason") not in CUTOFF_REASONS:
            problems.append(f"unknown reason {ev.get('reason')}")
        count = ev.get("backoff_count") or 0
        top, base = s["host_cutoff_max_ms"], s["host_cutoff_ms"]
        bases = [base * CUTOFF_MULTIPLIER ** (count - 1)] if count >= 1 else []
        bases = [b for b in bases if b < top] + ([top] if base * CUTOFF_MULTIPLIER ** count >= top else [])
        if not bases:
            problems.append(f"backoff count {count} fits no cut-off")
        elif not any(math.floor(b + EPSILON) <= hold <= b * (1 + CUTOFF_JITTER) + EPSILON for b in bases):
            problems.append(f"cut off {hold} ms, rule {min(bases):.0f} ms plus up to 20 %")
    end = reset - RESET_SLACK if reset is not None else instant(ev["time"]) + hold / 1000
    if back is not None and instant(back) < end:
        problems.append("back before the end")
    return problems


def refusal(r):
    detail = r.get("detail") or ""
    try:
        detail = json.loads(detail)["error"]["message"]
    except (ValueError, TypeError, KeyError):
        pass
    return f"{r.get('error')}: {' '.join(str(detail).split())[:60]}" if detail else str(r.get("error"))


def sort_key(item):
    key = item[0] if isinstance(item, tuple) and isinstance(item[0], tuple) else item
    return tuple((0, KINDS.index(k)) if k in KINDS else (1, str(k)) for k in key)


def fmt(v, digits=2):
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


def counts(d):
    return ", ".join(f"{k} {v}" for k, v in d.items()) or "—"


def markdown(title, a, by_run):
    out = [f"# {title}", ""]
    lg = a.log
    out += [f"Log lines {lg['lines']}, {lg['first']} to {lg['last']}"
            + (", the file ends early" if lg["truncated"] else "") + f". Epochs {a.cal.epochs[0][0]} to "
            f"{a.cal.epochs[-1][0]}, {a.cal.start} to {a.cal.end}.", ""]
    if a.skipped:
        out += [f"Unreadable participant snapshots, skipped: {', '.join(a.skipped)}.", ""]
    if a.client:
        out += ["## Client", "", "| Gateway | Model | Epoch | Window | Sent | Completed | First token p50 / p95, s "
                "| Total p50 / p95, s | Refusals |", "|---|---|---|---|---|---|---|---|---|"]
        for r in a.client_rows(by_run):
            out.append(f"| {r['gateway']} | {r['model']} | {r['epoch']} | {r['window']} | {r['sent']} | "
                       f"{100 * r['completed_share']:.1f} % | {fmt(r['first_token_p50_s'])} / "
                       f"{fmt(r['first_token_p95_s'])} | {fmt(r['total_p50_s'], 1)} / {fmt(r['total_p95_s'], 1)} | "
                       f"{counts(r['refusals'])} |")
        out.append("")
    out += ["## Requests", "", "| Model | Epoch | Window | Requests | Outcomes | Attempts per request "
            "| More than one attempt |", "|---|---|---|---|---|---|---|"]
    for r in a.request_rows(by_run):
        out.append(f"| {r['model']} | {r['epoch']} | {r['window']} | {r['requests']} | {counts(r['outcomes'])} | "
                   f"{fmt(r['attempts_per_request'], 3)} | {r['more_than_one_attempt']} |")
    out += ["", "## Hosts", "", "| Host | Model | Epoch | Window | Attempts | Outcomes | First token p50 / p95, ms "
            "| Longest pause, ms | Failures to the client |", "|---|---|---|---|---|---|---|---|---|"]
    for r in a.host_rows(by_run):
        out.append(f"| {r['host']} | {r['model']} | {r['epoch']} | {r['window']} | {r['attempts']} | "
                   f"{counts(r['outcomes'])} | {fmt(r['first_token_p50_ms'])} / {fmt(r['first_token_p95_ms'])} | "
                   f"{fmt(r['longest_pause_ms'])} | {r['failures_to_client']} |")
    if a.participants:
        out += ["", "## Hosts per epoch", "", "| Host | Model | Epoch | Assigned nonces | Misses | Invalid "
                "| Timeouts applied |", "|---|---|---|---|---|---|---|"]
        for r in a.protocol_rows(by_run):
            out.append(f"| {r['host']} | {r['model']} | {r['epoch']} | {r['assigned_nonces']} | {r['misses']} | "
                       f"{r['invalid']} | {r['timeouts_applied']} |")
    out += ["", "## Quarantine", "", "| Host | Model | Epoch | Mechanism | Reason | Count | Start | End | Duration, s "
            "| Back | Hosts of the model | Attempts sent during | Applied | Status | Note |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in a.quarantine_rows():
        out.append(f"| {r['host']} | {r['model']} | {r['epoch']} | {r['mechanism']} | {r['reason']} | {r['count']} | "
                   f"{r['start']} | {r['end']} | {fmt(r['duration_s'], 3)} | {fmt(r['back'])} | "
                   f"{r['hosts_of_model']} | {fmt(r['sent_during'])} | {r['applied']} | {r['status']} | "
                   f"{r['note'] or '—'} |")
    return "\n".join(out) + "\n"


def expand(patterns):
    return sorted({p for pat in patterns or [] for p in glob.glob(pat)})


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--log", required=True, help="gateway log, plain or .gz")
    ap.add_argument("--windows", required=True, help="TSV with window, start_utc, end_utc")
    ap.add_argument("--to", required=True, help="end of the last epoch, UTC, such as 2026-12-11T06:07:45Z")
    ap.add_argument("--client", action="append", help="load.py records, a glob; may repeat")
    ap.add_argument("--target", help="keep client records whose target contains this text")
    ap.add_argument("--participants", action="append", help="stats API participants JSON, a glob; may repeat")
    ap.add_argument("--settings", help="quarantine settings JSON; without it quarantine checks are SKIP")
    ap.add_argument("--by", choices=("epoch", "run"), default="epoch")
    ap.add_argument("--title", default="Host behavior")
    ap.add_argument("--json", help="write the tables as JSON here")
    args = ap.parse_args(argv)

    settings = None
    if args.settings:
        with open(args.settings) as fh:
            settings = json.load(fh)
    a = Analysis(Calendar(load_windows(args.windows), second(args.to)), settings)
    a.read_gateway_log(args.log)
    a.read_participants(expand(args.participants))
    a.read_client(expand(args.client), args.target)
    by_run = args.by == "run"
    sys.stdout.write(markdown(args.title, a, by_run))
    if args.json:
        with open(args.json, "w") as fh:
            json.dump({"log": a.log, "epochs": [list(e) for e in a.cal.epochs],
                       "skipped_snapshots": a.skipped, "client": a.client_rows(by_run),
                       "requests": a.request_rows(by_run),
                       "hosts": a.host_rows(by_run),
                       "hosts_per_epoch": a.protocol_rows(by_run), "quarantine": a.quarantine_rows()}, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
