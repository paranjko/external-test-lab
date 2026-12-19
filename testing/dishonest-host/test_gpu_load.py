import io
import json
import unittest

import gpu_load

IDLE = {"state": "INFERENCE", "poc_status": "IDLE"}
POC = {"state": "INFERENCE", "poc_status": "GENERATING"}
POW = {"state": "POW", "poc_status": "IDLE"}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FakeLoad:
    def __init__(self, clock):
        self.clock, self.runs = clock, 0

    def run(self, seconds):
        self.clock.t += seconds
        self.runs += 1
        return int(seconds * 1e9)


class RunnerTest(unittest.TestCase):
    def runner(self, states, **cfg):
        self.clock, self.log, self.loads = Clock(), io.StringIO(), []
        states = iter(states)

        def state(url):
            s = next(states)
            if isinstance(s, Exception):
                raise s
            return s

        def factory(mb):
            self.loads.append(FakeLoad(self.clock))
            return self.loads[-1]

        conf = gpu_load.Config(poll_s=2, log_s=4, log=self.log, **cfg)
        return gpu_load.Runner(conf, factory, state=state, clock=self.clock, sleep=self.clock.sleep)

    def events(self):
        return [json.loads(line) for line in self.log.getvalue().splitlines()]

    def test_stops_when_the_first_poc_after_the_start_ends(self):
        r = self.runner([IDLE, IDLE, POC, POC, IDLE])
        self.assertEqual(r.run(), "poc_ended")
        self.assertEqual(self.loads[0].runs, 4)
        states = [e["poc_status"] for e in self.events() if e["event"] == "state"]
        self.assertEqual(states, ["IDLE", "GENERATING", "IDLE"])

    def test_a_poc_running_at_the_start_does_not_count(self):
        r = self.runner([POW, IDLE, POW, IDLE])
        self.assertEqual(r.run(), "poc_ended")
        self.assertEqual(self.loads[0].runs, 3)

    def test_stop_at_ends_the_load_without_a_poc(self):
        r = self.runner([IDLE] * 100, stop_at=1010.0)
        self.assertEqual(r.run(), "stop_at")
        self.assertEqual(self.clock.t, 1010.0)

    def test_waits_for_start_at_before_loading(self):
        r = self.runner([IDLE, POC, IDLE], start_at=1100.0)
        self.assertEqual(r.run(), "poc_ended")
        start = [e for e in self.events() if e["event"] == "start"][0]
        self.assertEqual(start["ts"], "1970-01-01T00:18:20Z")

    def test_state_errors_keep_the_load_and_are_logged_once(self):
        r = self.runner([IDLE, OSError("refused"), OSError("refused"), POC, IDLE])
        self.assertEqual(r.run(), "poc_ended")
        self.assertEqual(self.loads[0].runs, 4)
        self.assertEqual(sum(e["event"] == "state_error" for e in self.events()), 1)

    def test_rate_is_logged(self):
        r = self.runner([IDLE, IDLE, IDLE, POC, IDLE])
        r.run()
        rates = [e["gb_per_s"] for e in self.events() if e["event"] == "rate"]
        self.assertEqual(rates, [1.0, 1.0])

    def test_a_signal_stops_the_load(self):
        r = self.runner([IDLE] * 100)
        state = r.state

        def state_then_signal(url):
            r.stopping = self.loads[0].runs >= 2
            return state(url)

        r.state = state_then_signal
        self.assertEqual(r.run(), "signal")
        self.assertEqual(self.loads[0].runs, 3)


class HelpersTest(unittest.TestCase):
    def test_in_poc(self):
        self.assertFalse(gpu_load.in_poc(IDLE))
        self.assertTrue(gpu_load.in_poc(POC))
        self.assertTrue(gpu_load.in_poc(POW))

    def test_times_need_an_offset(self):
        self.assertEqual(gpu_load.parse_time("2026-12-20T00:00+07:00"), gpu_load.parse_time("2026-12-19T17:00+00:00"))
        self.assertEqual(gpu_load.parse_time(""), 0.0)
        with self.assertRaises(ValueError):
            gpu_load.parse_time("2026-12-20T00:00")


if __name__ == "__main__":
    unittest.main()
