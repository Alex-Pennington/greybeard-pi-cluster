"""Offline tests for the re-probe of a host held by the hooks check alone (x86_lane.recheck_held) and for the
scheduled refresh that finds the x86 lock busy. The state rules tests use the real x86.state and checks."""
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_x86 as t86  # noqa: E402
import test_x86_lane as lanes  # noqa: E402
import x86  # noqa: E402
import x86_hosts  # noqa: E402
import x86_lane  # noqa: E402

SCOPE = "session-7.scope"


def reset():
    x86_lane.HELD.clear()


class Held(lanes.Lane):
    """The lane harness with a host whose state follows its last probe, as the stored snapshot does: a probe
    that sees the foreign scope holds it."""

    def setUp(self):
        super().setUp()
        reset()
        self.addCleanup(reset)
        self.scope, self.stored, self.probes, self.order = {}, {}, [], []
        p = patch.object(x86, "checks", side_effect=lambda rec, row, *a: dict(hooks=not row["scope"]))
        p.start()
        self.addCleanup(p.stop)

    def look(self, rec):
        name = rec["name"]
        self.probes.append((name, self.now[0]))
        self.order.append(("probe", name, len(self.sim.started)))
        self.stored[name] = bool(self.scope.get(name))
        return dict(self.row(), scope=self.stored[name])

    def members(self, now=None):
        return {rec["name"]: ("held" if self.stored.get(rec["name"]) else "ready", rec,
                              dict(self.row(), scope=self.stored.get(rec["name"], False)),
                              dict(hooks=not self.stored.get(rec["name"])))
                for rec in x86_hosts.records()}

    def route(self, name=lanes.NAME, folder=None, **kw):
        route = super().route(name, folder, **kw)
        route.probe = self.look
        return route

    def state_of(self, name="x86-munin"):
        return self.members()[name][0]

    def seen(self, name="x86-munin"):
        return [at for host, at in self.probes if host == name]

    def test_a_transient_foreign_scope_clears_and_the_host_is_ready_in_seconds(self):
        self.scope["x86-munin"] = True
        self.step()                         # The live audit meets the scope: nothing starts, the host is held.
        self.assertEqual((self.state_of(), self.sim.started), ("held", []))
        self.scope["x86-munin"] = False     # The session is gone.
        held = self.now[0]
        self.assertLessEqual(x86_lane.pace(15, clock=lambda: held), x86_lane.HELD_BACKOFF[0])
        self.step(advance=x86_lane.HELD_BACKOFF[0])
        self.assertEqual(self.state_of(), "ready")
        self.assertEqual(self.seen()[-1] - held, x86_lane.HELD_BACKOFF[0])
        self.assertEqual(x86_lane.pace(15, clock=lambda: self.now[0] + 0.1), x86_lane.PACE_MIN)
        self.step(advance=x86_lane.PACE_MIN)
        self.assertEqual(len(self.sim.started), 1)      # The smoke task.
        self.assertEqual(x86_lane.HELD, {})

    def test_a_host_is_not_probed_before_its_delay(self):
        self.scope["x86-munin"] = True
        self.step()
        probes = len(self.probes)
        self.step(advance=x86_lane.HELD_BACKOFF[0] - 1)
        self.assertEqual(len(self.probes), probes)

    def test_a_persistent_scope_keeps_the_host_held_and_the_backoff_is_bounded(self):
        self.scope["x86-munin"] = True
        self.step()
        for _ in range(300):
            self.step(advance=1)
            self.assertEqual(self.state_of(), "held")
        self.assertEqual(self.sim.started, [])
        times = self.seen()[1:]             # The first is the audit's.
        gaps = [b - a for a, b in zip(times, times[1:])]
        self.assertEqual(gaps, [10, 20, 60, 60, 60, 60])

    def test_a_held_host_does_not_slow_the_others(self):
        x86_hosts.add("x86-thridi", "thridi.internal", "gbx86", "/k", 4, True, key=t86.key())
        x86_hosts.update("x86-thridi", mem_budget=24576, max_tasks=2)
        lanes.x86_book.set_headroom("x86-thridi", 0)
        x86.atomic(x86.base() / "managed" / "x86-thridi.json", json.dumps(dict(bundles=[self.digest])))
        self.scope["x86-thridi"] = self.stored["x86-thridi"] = True
        self.step()                                     # The smoke on the good host, at once.
        self.assertEqual([u["host"] for u in self.sim.units.values()], ["x86-munin"])
        self.finish_task(0)
        self.order.clear()
        self.step(advance=x86_lane.HELD_BACKOFF[0])
        self.assertEqual(len(self.sim.running()), self.cap)     # The good host is filled.
        held = [n for kind, n, started in self.order if n == "x86-thridi"]
        self.assertEqual(len(held), 1)
        self.assertEqual(self.order[-1], ("probe", "x86-thridi", len(self.sim.started)))  # After the launches.
        self.assertEqual(self.state_of("x86-thridi"), "held")

    def test_a_busy_lock_is_not_an_attempt(self):
        self.scope["x86-munin"] = True
        self.stored["x86-munin"] = True
        route = self.route()
        x86_lane.recheck_held(route)
        self.now[0] += x86_lane.HELD_BACKOFF[0]
        with x86.exclusive():
            x86_lane.recheck_held(route)
        self.assertEqual(self.probes, [])
        self.assertEqual(x86_lane.HELD["x86-munin"][0], 0)
        self.scope["x86-munin"] = False
        self.now[0] += x86_lane.HELD_BACKOFF[0]
        x86_lane.recheck_held(route)
        self.assertEqual(self.state_of(), "ready")


class Rules(t86.Pool):
    """Which hosts are probed again, and what clears one, with the real state and checks."""

    def setUp(self):
        super().setUp()
        reset()
        self.addCleanup(reset)

    def foreign(self):
        hooks = x86.expected_hooks("x86-munin")
        return dict(hooks, processes=[SCOPE])

    def status(self):
        return x86.state()["x86-munin"][0]

    def test_only_a_host_held_by_hooks_alone(self):
        self.admit()
        self.assertEqual(x86_lane.held_for_hooks(), {})
        self.admit(hooks=self.foreign())
        self.assertEqual(list(x86_lane.held_for_hooks()), ["x86-munin"])
        self.admit(hooks=self.foreign(), swap=1, synced="no")   # Another failed check: not this path.
        self.assertEqual(self.status(), "held")
        self.assertEqual(x86_lane.held_for_hooks(), {})

    def recheck(self, answer):
        clock = [0.0]

        class Route:
            def clock(self):
                return clock[0]

            def probe(self, rec):
                return x86.probe(rec)
        with patch.object(x86, "remote", return_value=answer):
            x86_lane.recheck_held(Route())
            clock[0] += x86_lane.HELD_BACKOFF[0]
            x86_lane.recheck_held(Route())

    def test_a_clean_probe_makes_it_ready(self):
        row = self.admit(hooks=self.foreign())
        clean = dict(row, hooks=x86.expected_hooks("x86-munin"))
        self.recheck((0, json.dumps(clean).encode()))
        self.assertEqual(self.status(), "ready")

    def test_a_probe_that_still_sees_it_keeps_it_held(self):
        row = self.admit(hooks=self.foreign())
        self.recheck((0, json.dumps(row).encode()))
        self.assertEqual(self.status(), "held")

    def test_a_failed_probe_never_makes_it_ready(self):
        self.admit(hooks=self.foreign())
        self.recheck((255, b""))
        self.assertEqual(self.status(), "offline")


class Refresh(t86.Pool):
    """The timer's refresh when a lane step holds the x86 lock."""

    def run_refresh(self, skips, limit=30):
        results, waits, clock = [dict(skipped="busy", probed={})] * skips, [], [0.0]

        def once():
            return results.pop(0) if results else dict(probed={}, failed=0)

        def sleep(seconds):
            waits.append(seconds)
            clock[0] += seconds
        return x86_lane.refresh(once, sleep=sleep, clock=lambda: clock[0]), waits

    def test_a_skip_is_retried_while_a_host_is_held(self):
        self.admit(hooks=dict(x86.expected_hooks("x86-munin"), processes=[SCOPE]))
        result, waits = self.run_refresh(2)
        self.assertNotIn("skipped", result)
        self.assertEqual(len(waits), 2)

    def test_the_retry_is_bounded(self):
        self.admit(hooks=dict(x86.expected_hooks("x86-munin"), processes=[SCOPE]))
        result, waits = self.run_refresh(1000)
        self.assertIn("skipped", result)
        self.assertEqual(sum(waits), x86_lane.REFRESH_RETRY_SECONDS)
        unit = (HERE / "x86-refresh.service.in").read_text()
        timeout = int(unit.split("TimeoutStartSec=")[1].split()[0])
        self.assertLess(x86.REFRESH_SECONDS + 40 + x86_lane.REFRESH_RETRY_SECONDS, timeout)

    def test_with_nothing_held_a_skip_stands(self):
        self.admit()
        result, waits = self.run_refresh(2)
        self.assertEqual((result["skipped"], waits), ("busy", []))

    def test_the_lane_entry_retries(self):
        self.admit(hooks=dict(x86.expected_hooks("x86-munin"), processes=[SCOPE]))
        results = [dict(skipped="busy", probed={}), dict(probed={"x86-munin": "probed"}, failed=0)]
        out, original = io.StringIO(), lambda: results.pop(0)
        with patch.object(x86, "refresh", original), patch.object(x86_lane.time, "sleep"), patch("sys.stdout", out):
            x86_lane.main(["refresh"])
            self.assertIs(x86.refresh, original)
        self.assertEqual(json.loads(out.getvalue())["probed"], {"x86-munin": "probed"})


if __name__ == "__main__":
    unittest.main()
