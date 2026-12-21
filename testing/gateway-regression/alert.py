#!/usr/bin/env python3
"""Send an alert about a failed regression run to a Telegram chat, in plain Russian.

TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID come from the environment; TELEGRAM_THREAD_ID picks a forum topic.
GATEWAY_LABEL names the stand, RUN_EVENT and RUN_SCHEDULE name the run; the gateway addresses in
GATEWAY_URL, GATEWAY_ADMIN_URL and GATEWAY_BASELINE_URL are replaced by *** in the text.
Usage: alert.py REPORT RUN_URL [TITLE]. Without the token or the chat id it prints SKIP and exits 0.
"""
import collections, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request

GROUPS = {
    "setup": "Подготовка прогона",
    "smoke": "Модель отвечает",
    "keys": "Ключи клиента",
    "bad-client": "Плохие запросы клиента",
    "admin": "Админ-маршруты закрыты",
    "body-stall": "Зависшее тело запроса (#310)",
    "cache": "Повтор запроса из кэша",
    "stream-drop": "Обрыв потока клиентом",
    "slow-reader": "Клиент медленно читает поток",
    "poc-drop": "Обрыв потоков на старте PoC",
    "hard-prompts": "Трудные промпты против базовой сборки",
    "poc-start": "Старт PoC (#311)",
}
POC_WORDS = (("s each side", "с до и после"), ("block ", "блок "), (" at ", " в "), ("before ", "до старта "),
             ("after ", "после "), ("no escrow capacity: ", "отказов «no escrow capacity»: "),
             ("no request got 200 after the start", "после старта ни одного 200"))
MAX_LINES = 10


def checks(n):
    word = "проверка" if n % 10 == 1 and n % 100 != 11 else (
        "проверки" if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else "проверок")
    verb = "упала" if word == "проверка" else ("упали" if word == "проверки" else "упало")
    return f"{verb} {n} {word}"


def run_kind(env):
    event, cron = env.get("RUN_EVENT", ""), env.get("RUN_SCHEDULE", "").split()
    if event == "schedule":
        return "Прогон по расписанию (раз в час)" if len(cron) > 1 and cron[1] == "*" else \
            "Прогон по расписанию (раз в сутки)"
    return {"repository_dispatch": "Прогон после установки gateway",
            "workflow_dispatch": "Прогон вручную"}.get(event, "Прогон")


def when(stamp):
    try:
        t = time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        t = time.gmtime()
    return time.strftime("%d.%m %H:%M UTC", t)


def reason(group, check, detail):
    if group == "poc-start":
        text = detail
        for a, b in POC_WORDS:
            text = text.replace(a, b)
        return text
    msg = re.search(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)"', detail)
    code = re.search(r"\b([45]\d\d)\b", detail)
    if msg:
        text = msg[1].replace("\\'", "'").replace('\\"', '"')
        return f"{code[1]} «{text}»" if code else f"«{text}»"
    return f"{check}: {detail[:100]}" if detail else check


def subject(check):
    first = check.split(" ", 1)[0].rstrip(":")
    return first.rsplit("/", 1)[-1] if "/" in first else ""


def message(report_path, run_url, title, env):
    label = " ".join(["Gateway", env.get("GATEWAY_LABEL", "").strip()]).strip()
    head = f"🔴 {label} — " + (f"{title}: " if title else "")
    try:
        with open(report_path, encoding="utf-8") as f:
            report = json.load(f)
        rows = report["results"]
    except (OSError, ValueError, KeyError, TypeError):
        return "\n".join([head + "прогон не дошёл до отчёта", f"{run_kind(env)}, {when(None)}", "",
                          "Пакет упал раньше, чем записал результаты: смотрите лог.", f"Подробности: {run_url}"])
    failed = [r for r in rows if r.get("verdict") == "FAIL"]
    counts = report.get("counts") or {}
    lines = [head + checks(len(failed)), f"{run_kind(env)}, {when(report.get('started'))}",
             f"Прошло {counts.get('PASS', 0)}, пропущено {counts.get('SKIP', 0)}", ""]
    if not failed:
        lines.append("Задание упало, но в отчёте нет упавших проверок: смотрите лог.")
    else:
        lines.append("Что сломалось:")
        seen = collections.Counter()
        for r in failed:
            model = subject(r.get("check", ""))
            what = GROUPS.get(r.get("group"), r.get("group", ""))
            seen[(what + (f" — {model}" if model else ""), reason(r.get("group"), r.get("check", ""),
                                                                  r.get("detail", "")))] += 1
        items = list(seen.items())
        for (what, why), n in items[:MAX_LINES]:
            lines.append(f"• {what}: {why}" + (f" ({n})" if n > 1 else ""))
        if len(items) > MAX_LINES:
            lines.append(f"• и ещё {len(items) - MAX_LINES}")
    return "\n".join(lines + ["", f"Подробности: {run_url}"])


def masked(text, env):
    for name in ("GATEWAY_URL", "GATEWAY_ADMIN_URL", "GATEWAY_BASELINE_URL"):
        url = env.get(name, "").strip()
        if not url:
            continue
        for value in {url, urllib.parse.urlsplit(url).hostname or ""}:
            if value:
                text = text.replace(value, "***")
    return text


def main(argv=None, env=None):
    env = os.environ if env is None else env
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) not in (2, 3):
        print(__doc__.splitlines()[5], file=sys.stderr)
        return 2
    token, chat = env.get("TELEGRAM_BOT_TOKEN", "").strip(), env.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        print("SKIP alert: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is not set")
        return 0
    text = masked(message(argv[0], argv[1], argv[2] if len(argv) == 3 else "", env), env)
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
