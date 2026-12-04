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

    def send(self, report, env=None):
        path = os.path.join(self.tmp.name, "report.json")
        if report is not None:
            with open(path, "w") as f:
                json.dump(report, f)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = alert.main([path, "https://example.invalid/run/1"], self.env if env is None else env)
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
        self.assertIn("FAIL 1, PASS 5, SKIP 2", data["text"])
        self.assertIn("- keys / wrong key", data["text"])
        self.assertNotIn("m/one stream", data["text"])
        self.assertNotIn(TOKEN, out)

    def test_run_without_report(self):
        self.send(None)
        self.assertIn("stopped before its report", Receiver.posts[0][1]["text"])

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
