"""Self-test of the Telegram alert against a local receiver."""
import contextlib, http.server, io, json, os, sys, tempfile, threading, unittest, urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alert  # noqa: E402

TOKEN = "123456:token-for-the-self-test"


class Receiver(http.server.BaseHTTPRequestHandler):
    posts = []

    def log_message(self, *_):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        Receiver.posts.append((self.path, dict(urllib.parse.parse_qsl(body))))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")


class Alert(unittest.TestCase):
    def setUp(self):
        Receiver.posts = []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.env = {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": "-100123", "TELEGRAM_THREAD_ID": "42",
                    "TELEGRAM_API": f"http://127.0.0.1:{self.server.server_port}"}
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def send(self, report, env=None, title=None):
        path = os.path.join(self.tmp.name, "report.json")
        if report is not None:
            with open(path, "w") as f:
                json.dump(report, f)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            argv = [path, "https://example.invalid/run/1"] + ([title] if title else [])
            code = alert.main(argv, self.env if env is None else env)
        return code, out.getvalue()

    def test_failed_checks_reach_the_topic(self):
        report = {"counts": {"PASS": 5, "FAIL": 1, "SKIP": 2},
                  "results": [{"group": "keys", "check": "wrong key", "verdict": "FAIL", "detail": "200"},
                              {"group": "smoke", "check": "m/one stream", "verdict": "PASS", "detail": ""}]}
        code, out = self.send(report)
        self.assertEqual(code, 0)
        (path, data), = Receiver.posts
        self.assertEqual(path, f"/bot{TOKEN}/sendMessage")
        self.assertEqual((data["chat_id"], data["message_thread_id"]), ("-100123", "42"))
        self.assertIn("упала 1 проверка", data["text"])
        self.assertIn("• Ключи клиента: wrong key: 200", data["text"])
        self.assertNotIn("m/one", data["text"])
        self.assertNotIn(TOKEN, out)

    def test_hourly_run_into_a_poc_reads_as_plain_text(self):
        busy = '503 {"error":{"message":"no escrow capacity"}}'
        zero = '503 {"error":{"message":"the model\'s weight-derived concurrency limit is zero"}}'
        report = {"started": "2026-12-05T20:28:43Z", "counts": {"PASS": 21, "FAIL": 6, "SKIP": 2}, "results": [
            {"group": "smoke", "check": "Qwen/Qwen3-4B-Thinking-2507 non-stream", "verdict": "FAIL", "detail": busy},
            {"group": "smoke", "check": "Qwen/Qwen3-4B-Thinking-2507 stream", "verdict": "FAIL", "detail": busy},
            {"group": "cache", "check": "repeat non-stream", "verdict": "FAIL", "detail": f"first {zero}; repeat {zero}"},
            {"group": "cache", "check": "repeat stream", "verdict": "FAIL", "detail": f"first {zero}; repeat {zero}"},
            {"group": "cache", "check": "cache hit counter", "verdict": "FAIL", "detail": "10 -> 10"},
            {"group": "stream-drop", "check": "client drops mid-stream", "verdict": "FAIL",
             "detail": "the stream did not start: 503 b'" + zero[4:] + "\\n'"}]}
        env = dict(self.env, GATEWAY_LABEL="node0 · 6.0.3", RUN_EVENT="schedule", RUN_SCHEDULE="17 * * * *")
        self.send(report, env=env)
        self.assertEqual(Receiver.posts[0][1]["text"], "\n".join([
            "🔴 Gateway node0 · 6.0.3 — упало 6 проверок",
            "Прогон по расписанию (раз в час), 05.12 20:28 UTC",
            "Прошло 21, пропущено 2",
            "",
            "Что сломалось:",
            "• Модель отвечает — Qwen3-4B-Thinking-2507: 503 «no escrow capacity» (2)",
            "• Повтор запроса из кэша: 503 «the model's weight-derived concurrency limit is zero» (2)",
            "• Повтор запроса из кэша: cache hit counter: 10 -> 10",
            "• Обрыв потока клиентом: 503 «the model's weight-derived concurrency limit is zero»",
            "",
            "Подробности: https://example.invalid/run/1"]))

    def test_poc_start_failure(self):
        report = {"started": "2026-12-05T12:38:11Z", "counts": {"PASS": 0, "FAIL": 1, "SKIP": 1}, "results": [
            {"group": "poc-start", "check": "Qwen/Qwen3-8B: no escrow capacity around the PoC start", "verdict": "FAIL",
             "detail": "block 724558 at 14:27:54 UTC, 30 s each side: before 200:9; after 503:11; "
                       "no escrow capacity: 10"}]}
        env = dict(self.env, GATEWAY_LABEL="node0 · 6.0.3", RUN_EVENT="schedule", RUN_SCHEDULE="47 3 * * *")
        self.send(report, env=env, title="старт PoC")
        text = Receiver.posts[0][1]["text"]
        self.assertTrue(text.startswith("🔴 Gateway node0 · 6.0.3 — старт PoC: упала 1 проверка\n"
                                        "Прогон по расписанию (раз в сутки), 05.12 12:38 UTC"), text)
        self.assertIn("• Старт PoC (#311) — Qwen3-8B: блок 724558 в 14:27:54 UTC, 30 с до и после: "
                      "до старта 200:9; после 503:11; отказов «no escrow capacity»: 10", text)

    def test_gateway_address_never_reaches_the_chat(self):
        report = {"results": [{"group": "setup", "check": "models", "verdict": "FAIL",
                               "detail": "no answer from https://gw.example.test/v1 (gw.example.test refused)"}]}
        self.send(report, env=dict(self.env, GATEWAY_URL="https://gw.example.test/v1"))
        text = Receiver.posts[0][1]["text"]
        self.assertNotIn("gw.example.test", text)
        self.assertIn("***", text)

    def test_counts_and_run_kinds_in_russian(self):
        self.assertEqual([alert.checks(n) for n in (1, 2, 5, 11, 21, 22)],
                         ["упала 1 проверка", "упали 2 проверки", "упало 5 проверок", "упало 11 проверок",
                          "упала 21 проверка", "упали 22 проверки"])
        self.assertEqual(alert.run_kind({"RUN_EVENT": "repository_dispatch"}), "Прогон после установки gateway")
        self.assertEqual(alert.run_kind({"RUN_EVENT": "workflow_dispatch"}), "Прогон вручную")

    def test_run_without_report(self):
        self.send(None, env=dict(self.env, RUN_EVENT="repository_dispatch"))
        text = Receiver.posts[0][1]["text"]
        self.assertIn("прогон не дошёл до отчёта\nПрогон после установки gateway", text)
        self.assertIn("Пакет упал раньше, чем записал результаты", text)

    def test_skip_without_token(self):
        code, out = self.send({"results": []}, env={"TELEGRAM_CHAT_ID": "-100123"})
        self.assertEqual((code, Receiver.posts), (0, []))
        self.assertIn("SKIP", out)

    def test_refused_send_is_reported_without_the_token(self):
        env = dict(self.env, TELEGRAM_API="http://127.0.0.1:9")
        code, out = self.send({"results": []}, env=env)
        self.assertEqual(code, 1)
        self.assertNotIn(TOKEN, out)


if __name__ == "__main__":
    unittest.main()
