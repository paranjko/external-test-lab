#!/usr/bin/env python3
"""Tables per window and DevShard version from the files of devshard-sample.sh: inference time on the host,
outcomes, validations, memory, CPU and restarts of each devshardd process.

Usage: devshard-summary.py <sample dir> NAME=2026-12-11T14:20:00Z/2026-12-11T14:45:00Z ... [--per-host]
"""
import argparse
import collections
import datetime as dt
import glob
import os
import re
import zlib

LINE = re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{[^}]*\})?\s+(\S+)$')
LABEL = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')
KEEP = re.compile(r'^(devshardd_request_duration_seconds_(bucket|sum|count)|devshardd_request_errors_total|'
                  r'devshard_mlnode_call_seconds_(bucket|sum|count)|devshard_mlnode_attempts_total|'
                  r'devshard_request_terminal_total|devshard_interruption_total|devshard_validation_total|'
                  r'process_resident_memory_bytes|process_cpu_seconds_total|process_start_time_seconds)$')


GAUGES = {"process_resident_memory_bytes", "process_start_time_seconds"}


def ts(s):
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).timestamp()


def lines(path):
    """Lines of every complete gzip member; a member cut short by a kill is dropped."""
    with open(path, "rb") as f:
        d, text, rest = zlib.decompressobj(wbits=31), [], b""
        while chunk := rest or f.read(1 << 16):
            text.append(d.decompress(chunk))
            rest = b""
            if d.eof:
                yield from b"".join(text).decode(errors="replace").splitlines()
                d, text, rest = zlib.decompressobj(wbits=31), [], d.unused_data


def load(path, windows):
    series = collections.defaultdict(list)
    binaries = collections.defaultdict(set)
    for line in lines(path):
        parts = line.rstrip("\n").split("\t", 2)
        if len(parts) != 3 or not parts[0].isdigit():
            continue
        t, ver, rest = int(parts[0]), parts[1], parts[2]
        if not any(s <= t <= e for _, s, e in windows):
            continue
        if rest.startswith("binary "):
            binaries[ver].add(rest.split()[1][:12])
            continue
        m = LINE.match(rest)
        if not m or not KEEP.match(m.group(1)):
            continue
        labels = tuple(sorted(LABEL.findall(m.group(2) or "")))
        try:
            series[(ver, m.group(1), labels)].append((t, float(m.group(3))))
        except ValueError:
            pass
    return series, binaries


def in_window(points, s, e):
    return sorted(p for p in points if s <= p[0] <= e)


def increase(points, restarts=frozenset()):
    total = 0.0
    for (_, a), (t, b) in zip(points, points[1:]):
        total += b if b < a or t in restarts else b - a
    return total


def quantile(buckets, q):
    pts = sorted(buckets.items())
    if not pts or pts[-1][1] <= 0:
        return None
    target, lo, prev = q * pts[-1][1], 0.0, 0.0
    for le, c in pts:
        if c >= target:
            if le == float("inf"):
                return f">{lo:g}"
            return lo + (le - lo) * (target - prev) / (c - prev) if c > prev else le
        lo, prev = le, c
    return None


def fmt(v, nd=2):
    if v is None:
        return "-"
    if isinstance(v, str):
        return v
    return f"{v:.{nd}f}" if abs(v) < 100 else f"{v:.0f}"


def labels_dict(labels):
    return dict(labels)


def summarize(hosts, name, s, e, per_host):
    rows, outcomes, host_rows = [], [], []
    versions = sorted({k[0] for series, _ in hosts.values() for k in series})
    for ver in versions:
        agg = collections.Counter()
        inf_b, ml_b = collections.Counter(), collections.Counter()
        out = collections.Counter()
        rss, cpu, restarts, nhosts = {}, 0.0, 0, 0
        for host, (series, _) in sorted(hosts.items()):
            h = collections.Counter()
            starts = sorted(p for (v, metric, _), points in series.items()
                            if v == ver and metric == "process_start_time_seconds" for p in in_window(points, s, e))
            restarted = frozenset(b[0] for a, b in zip(starts, starts[1:]) if b[1] != a[1])
            for (v, metric, labels), points in series.items():
                if v != ver:
                    continue
                pts = in_window(points, s, e)
                if starts and pts and pts[0][0] > starts[0][0] and metric not in GAUGES:
                    pts = [(max(t for t, _ in starts if t < pts[0][0]), 0.0)] + pts
                if len(pts) < 2:
                    continue
                lab = labels_dict(labels)
                h["span"] = max(h["span"], pts[-1][0] - pts[0][0])
                if metric == "process_resident_memory_bytes":
                    h["rss"] = max(p[1] for p in pts) / 2**20
                elif metric == "process_cpu_seconds_total":
                    h["cpu"] = increase(pts, restarted) / (pts[-1][0] - pts[0][0])
                elif metric == "process_start_time_seconds":
                    h["restarts"] += sum(1 for a, b in zip(pts, pts[1:]) if b[1] != a[1])
                elif metric.startswith("devshardd_request_duration_seconds") and lab.get("operation") == "devshardd.inference":
                    if metric.endswith("_bucket"):
                        inf_b[float(lab["le"])] += increase(pts, restarted)
                    elif metric.endswith("_count"):
                        h["inf_n"] += increase(pts, restarted)
                    else:
                        h["inf_sum"] += increase(pts, restarted)
                elif metric.startswith("devshard_mlnode_call_seconds") and lab.get("path") == "execute" and lab.get("phase") == "total":
                    if metric.endswith("_bucket"):
                        ml_b[float(lab["le"])] += increase(pts, restarted)
                    elif metric.endswith("_count"):
                        h["ml_n"] += increase(pts, restarted)
                    else:
                        h["ml_sum"] += increase(pts, restarted)
                else:
                    d = increase(pts, restarted)
                    if not d:
                        continue
                    if metric == "devshard_request_terminal_total" and lab.get("reason") != "ok":
                        out[f"terminal {lab.get('terminal')} {lab.get('reason')}"] += d
                    elif metric == "devshard_interruption_total":
                        out[f"interruption {lab.get('class')} {lab.get('reason')}"] += d
                    elif metric == "devshardd_request_errors_total":
                        out[f"error {lab.get('operation')}"] += d
                    elif metric == "devshard_mlnode_attempts_total" and lab.get("outcome") != "ok":
                        out[f"mlnode {lab.get('path')} {lab.get('outcome')}"] += d
                    elif metric == "devshard_validation_total" and lab.get("stage") in ("validation_finished", "vote_published"):
                        out[f"validation {lab.get('stage')} {lab.get('status')}"] += d
            if not h:
                continue
            nhosts += 1
            for k in ("inf_n", "inf_sum", "ml_n", "ml_sum"):
                agg[k] += h[k]
            if h["span"]:
                agg["rate"] += h["inf_n"] / h["span"]
            cpu += h["cpu"]
            restarts += h["restarts"]
            if "rss" in h:
                rss[host] = h["rss"]
            if per_host:
                host_rows.append((name, ver, host, h))
        if not nhosts:
            continue
        n = agg["inf_n"]
        over10 = (inf_b.get(float("inf"), 0) - inf_b.get(10.0, 0)) / n * 100 if n else None
        q = [quantile(inf_b, x) for x in (0.5, 0.95, 0.99)]
        mq = [quantile(ml_b, x) for x in (0.5, 0.95)]
        top = max(rss.items(), key=lambda kv: kv[1]) if rss else None
        rows.append([name, ver, str(nhosts), f"{n:.0f}", fmt(agg["rate"]), fmt(agg["inf_sum"] / n if n else None),
                     " / ".join(fmt(x) for x in q), fmt(over10, 1),
                     " / ".join(fmt(x) for x in mq), f"{top[1]:.0f} ({top[0]})" if top else "-",
                     fmt(cpu), str(restarts)])
        for k, v in sorted(out.items(), key=lambda kv: -kv[1]):
            outcomes.append([name, ver, k, f"{v:.0f}"])
    return rows, outcomes, host_rows


def table(head, rows):
    print("| " + " | ".join(head) + " |")
    print("|" + "---|" * len(head))
    for r in rows:
        print("| " + " | ".join(r) + " |")
    print()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir")
    ap.add_argument("windows", nargs="+", help="NAME=START/END, UTC, %%Y-%%m-%%dT%%H:%%M:%%SZ")
    ap.add_argument("--per-host", action="store_true")
    a = ap.parse_args()
    windows = []
    for w in a.windows:
        n, span = w.split("=", 1)
        lo, hi = span.split("/")
        windows.append((n, ts(lo), ts(hi)))
    hosts, bins = {}, collections.defaultdict(set)
    for path in sorted(glob.glob(os.path.join(a.dir, "devshard-*.tsv.gz"))):
        host = os.path.basename(path)[len("devshard-"):-len(".tsv.gz")]
        series, b = load(path, windows)
        hosts[host] = (series, b)
        for v, shas in b.items():
            bins[v] |= shas
    print("Binaries: " + ", ".join(f"{v} {' '.join(sorted(s))}" for v, s in sorted(bins.items())) + "\n")
    rows, outs, per = [], [], []
    for n, s, e in windows:
        r, o, p = summarize(hosts, n, s, e, a.per_host)
        rows += r
        outs += o
        per += p
    table(["Window", "Version", "Hosts", "Inference requests", "Per s", "Mean, s", "p50 / p95 / p99, s",
           "Over 10 s, %", "ML node call p50 / p95, s", "Max RSS, MiB (host)", "CPU, cores", "Restarts"], rows)
    table(["Window", "Version", "Outcome", "Count"], outs)
    if a.per_host:
        table(["Window", "Version", "Host", "Inference requests", "Mean, s", "Max RSS, MiB", "CPU, cores", "Restarts"],
              [[n, v, h, f"{x['inf_n']:.0f}", fmt(x['inf_sum'] / x['inf_n'] if x['inf_n'] else None),
                fmt(x.get('rss')), fmt(x['cpu']), str(x['restarts'])] for n, v, h, x in per])


if __name__ == "__main__":
    main()
