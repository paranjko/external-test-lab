#!/usr/bin/env python3
"""Send a short alert about a failed regression run to a Telegram chat.

TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID come from the environment; TELEGRAM_THREAD_ID picks a forum topic.
Usage: alert.py REPORT RUN_URL [TITLE]. Without the token or the chat id it prints SKIP and exits 0.
"""
import json, os, sys, urllib.error, urllib.parse, urllib.request


def message(report_path, run_url, title):
    try:
        with open(report_path, encoding="utf-8") as f:
            report = json.load(f)
        rows = report["results"]
    except (OSError, ValueError, KeyError, TypeError):
        return f"{title}: the run stopped before its report\n{run_url}"
    failed = [r for r in rows if r.get("verdict") == "FAIL"]
    counts = report.get("counts") or {}
    head = f"{title}: FAIL {len(failed)}, PASS {counts.get('PASS', 0)}, SKIP {counts.get('SKIP', 0)}"
    lines = [head] + [f"- {r['group']} / {r['check']}" for r in failed[:10]]
    if len(failed) > 10:
        lines.append(f"- and {len(failed) - 10} more")
    if not failed:
        lines.append("the job failed with no FAIL row")
    return "\n".join(lines + [run_url])


def main(argv=None, env=None):
    env = os.environ if env is None else env
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) not in (2, 3):
        print(__doc__.splitlines()[3], file=sys.stderr)
        return 2
    token, chat = env.get("TELEGRAM_BOT_TOKEN", "").strip(), env.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        print("SKIP alert: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is not set")
        return 0
    text = message(argv[0], argv[1], argv[2] if len(argv) == 3 else "gateway regression")
    data = {"chat_id": chat, "text": text, "disable_web_page_preview": "true"}
    if env.get("TELEGRAM_THREAD_ID", "").strip():
        data["message_thread_id"] = env["TELEGRAM_THREAD_ID"].strip()
    api = env.get("TELEGRAM_API", "https://api.telegram.org").rstrip("/")
    req = urllib.request.Request(f"{api}/bot{token}/sendMessage", urllib.parse.urlencode(data).encode())
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            print(f"alert sent: {resp.status}")
            return 0
    except urllib.error.HTTPError as e:
        print(f"alert not sent: HTTP {e.code}")
    except (OSError, ValueError) as e:
        print(f"alert not sent: {type(e).__name__}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
