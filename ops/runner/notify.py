#!/usr/bin/env python3
"""Post the result of the drift check to a Telegram forum topic, in Russian.

RESULT is the drift job result; DRIFT, ISSUE_URL and RUNNER_LOG are its outputs; RUN_URL and RUN_EVENT name the run.
TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID come from secrets, TELEGRAM_THREAD_ID picks the topic.
Without the token or the chat id it prints a warning and exits 0; a failed send exits 1.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def message(env):
    result, drift = env.get("RESULT", ""), env.get("DRIFT", "")
    if result == "success":
        head = "🟢 Хосты совпадают с репозиторием"
    elif result == "failure" and drift == "yes":
        head = "🟠 Хосты расходятся с репозиторием"
    elif result == "cancelled":
        head = "⚪ Сверка хостов отменена"
    else:
        head = "🔴 Сверка хостов не прошла: ошибка прогона"
    kind = {"schedule": "По расписанию", "workflow_dispatch": "Вручную"}.get(env.get("RUN_EVENT", ""), "Прогон")
    lines = [head, f"{kind}, {time.strftime('%d.%m %H:%M UTC', time.gmtime())}"]
    if drift == "yes" and env.get("ISSUE_URL"):
        lines.append(f"Что расходится: {env['ISSUE_URL']}")
    if env.get("RUNNER_LOG"):
        lines.append(f"Расходятся вход по SSH или fail2ban. Список на node15: {env['RUNNER_LOG']}")
    lines.append(f"Прогон: {env['RUN_URL']}")
    return "\n".join(lines)


def main():
    env = os.environ
    text = message(env)
    print(text.splitlines()[0])  # this log is public
    token, chat = env.get("TELEGRAM_BOT_TOKEN", ""), env.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat:
        print("::warning::no Telegram token or chat id, nothing sent")
        return
    body = {"chat_id": chat, "text": text, "disable_web_page_preview": "true"}
    if env.get("TELEGRAM_THREAD_ID"):
        body["message_thread_id"] = env["TELEGRAM_THREAD_ID"]
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage",
                                 data=urllib.parse.urlencode(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            ok = json.load(resp).get("ok")
    except urllib.error.HTTPError as e:
        try:
            detail = json.load(e).get("description", "")
        except ValueError:
            detail = ""
        sys.exit(f"Telegram refused the message: HTTP {e.code} {detail}")
    except (urllib.error.URLError, TimeoutError) as e:
        sys.exit(f"Telegram is unreachable: {getattr(e, 'reason', e)}")
    if not ok:
        sys.exit("Telegram did not accept the message")


if __name__ == "__main__":
    main()
