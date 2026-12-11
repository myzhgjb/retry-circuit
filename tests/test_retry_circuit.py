import sys
import os
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from retry_circuit import (
    CallOutcome, CircuitBreaker, CircuitState, ExecutionStats, FallbackChain,
    Jitter, PermanentError, RetryPolicy, ResilientExecutor, TransientError,
    collect_stats, demo,
)


class TestRetryPolicy(unittest.TestCase):
    def test_invalid_attempts(self):
        with self.assertRaises(ValueError):
            RetryPolicy(max_attempts=0)

    def test_exponential_delay(self):
        p = RetryPolicy(base_delay=0.1, multiplier=2.0, max_delay=10)
        self.assertAlmostEqual(p.delay_for(1), 0.1)
        self.assertAlmostEqual(p.delay_for(2), 0.2)
        self.assertAlmostEqual(p.delay_for(3), 0.4)

    def test_delay_capped(self):
        p = RetryPolicy(base_delay=1, multiplier=10, max_delay=5)
        self.assertEqual(p.delay_for(5), 5)

    def test_default_attempts(self):
        self.assertEqual(RetryPolicy().max_attempts, 3)


class TestCircuitBreaker(unittest.TestCase):
    def test_starts_closed(self):
        self.assertEqual(CircuitBreaker().state, CircuitState.CLOSED)

    def test_opens_after_threshold(self):
        cb = CircuitBreaker(failure_threshold=2)
        cb.on_failure(0.0)
        self.assertEqual(cb.state, CircuitState.CLOSED)
        cb.on_failure(0.0)
        self.assertEqual(cb.state, CircuitState.OPEN)

    def test_reject_while_open(self):
        cb = CircuitBreaker(failure_threshold=1, cooldown=10)
        cb.on_failure(0.0)
        self.assertIsNotNone(cb.before_call(1.0))

    def test_half_open_after_cooldown(self):
        cb = CircuitBreaker(failure_threshold=1, cooldown=5, half_open_max=1)
        cb.on_failure(0.0)
        self.assertIsNone(cb.before_call(6.0))  # 冷却结束, 进入半开
        self.assertEqual(cb.state, CircuitState.HALF_OPEN)

    def test_success_closes(self):
        cb = CircuitBreaker(failure_threshold=1, cooldown=5)
        cb.on_failure(0.0)
        cb.before_call(6.0)
        cb.on_success()
        self.assertEqual(cb.state, CircuitState.CLOSED)
        self.assertEqual(cb.failures, 0)

    def test_reset(self):
        cb = CircuitBreaker(failure_threshold=1)
        cb.on_failure(0.0)
        cb.reset()
        self.assertEqual(cb.state, CircuitState.CLOSED)
        self.assertEqual(cb.failures, 0)


class TestResilientExecutor(unittest.TestCase):
    def setUp(self):
        self.now = [0.0]
        self.sleeps = []
        self.ex = ResilientExecutor(
            RetryPolicy(max_attempts=3, base_delay=0.01),
            CircuitBreaker(failure_threshold=3, cooldown=0.05),
            clock=lambda: self.now[0],
            sleeper=lambda d: (self.sleeps.append(d), self.now.__setitem__(0, self.now[0] + d)),
        )

    def test_success_first_try(self):
        self.ex.register("ok", lambda: 42)
        rec = self.ex.call("ok")
        self.assertEqual(rec.outcome, CallOutcome.SUCCESS)
        self.assertEqual(rec.result, 42)
        self.assertEqual(rec.attempts, 1)

    def test_transient_retry_then_success(self):
        n = [0]
        def flaky():
            n[0] += 1
            if n[0] < 3:
                raise TransientError("抖动")
            return "ok"
        self.ex.register("flaky", flaky)
        rec = self.ex.call("flaky")
        self.assertEqual(rec.outcome, CallOutcome.SUCCESS)
        self.assertEqual(rec.attempts, 3)
        self.assertEqual(len(self.sleeps), 2)

    def test_permanent_no_retry(self):
        def bad():
            raise PermanentError("非法")
        self.ex.register("bad", bad)
        rec = self.ex.call("bad")
        self.assertEqual(rec.attempts, 1)
        self.assertIn("永久故障", rec.error)

    def test_unknown_tool(self):
        rec = self.ex.call("missing")
        self.assertEqual(rec.outcome, CallOutcome.FAILURE)
        self.assertEqual(rec.attempts, 0)

    def test_exhausted_retries(self):
        def down():
            raise TransientError("挂了")
        self.ex.register("down", down)
        rec = self.ex.call("down")
        self.assertEqual(rec.outcome, CallOutcome.FAILURE)
        self.assertEqual(rec.attempts, 3)

    def test_circuit_opens_after_repeated_failures(self):
        def down():
            raise TransientError("挂了")
        self.ex.register("down", down)
        self.ex.call("down")
        self.assertEqual(self.ex.breaker.state, CircuitState.OPEN)

    def test_rejected_when_open(self):
        def down():
            raise TransientError("挂了")
        self.ex.register("down", down)
        self.ex.register("ok", lambda: 1)
        self.ex.call("down")  # 触发熔断
        rec = self.ex.call("ok")
        self.assertEqual(rec.outcome, CallOutcome.REJECTED)

    def test_stats(self):
        self.ex.register("ok", lambda: 1)
        self.ex.call("ok")
        self.ex.call("ok")
        self.assertEqual(self.ex.stats(), {"success": 2})

    def test_summary_format(self):
        self.ex.register("ok", lambda: 1)
        rec = self.ex.call("ok")
        self.assertIn("SUCCESS", rec.summary())
        self.assertIn("ok", rec.summary())

    def test_demo_runs(self):
        text = demo()
        self.assertIn("retry-circuit 演示", text)
        self.assertIn("熔断期间快速失败", text)


class TestJitter(unittest.TestCase):
    def test_invalid_mode(self):
        with self.assertRaises(ValueError):
            Jitter(mode="bad")

    def test_none_mode(self):
        self.assertEqual(Jitter(mode="none").apply(1.0), 1.0)

    def test_full_range(self):
        j = Jitter(mode="full", seed=1)
        for _ in range(20):
            self.assertTrue(0 <= j.apply(1.0) <= 1.0)

    def test_equal_range(self):
        j = Jitter(mode="equal", seed=2)
        v = j.apply(1.0)
        self.assertTrue(0.5 <= v <= 1.0)

    def test_deterministic(self):
        self.assertEqual(Jitter(seed=7).apply(1.0), Jitter(seed=7).apply(1.0))


class TestFallbackChain(unittest.TestCase):
    def setUp(self):
        self.ex = ResilientExecutor(RetryPolicy(max_attempts=1),
                                    CircuitBreaker(failure_threshold=99),
                                    clock=lambda: 0.0, sleeper=lambda d: None)

    def test_fallback_to_backup(self):
        def bad():
            raise TransientError("坏")
        self.ex.register("a", bad)
        self.ex.register("b", lambda: "备用")
        rec = FallbackChain(self.ex).add("a").add("b").run()
        self.assertEqual(rec.outcome, CallOutcome.SUCCESS)
        self.assertIn("回退链", rec.error)

    def test_all_fail(self):
        def bad():
            raise TransientError("坏")
        self.ex.register("a", bad)
        self.ex.register("b", bad)
        rec = FallbackChain(self.ex).add("a").add("b").run()
        self.assertEqual(rec.outcome, CallOutcome.FAILURE)
        self.assertIn("全部失败", rec.error)

    def test_empty_chain(self):
        rec = FallbackChain(self.ex).run()
        self.assertEqual(rec.outcome, CallOutcome.FAILURE)
        self.assertIn("为空", rec.error)


class TestExecutionStats(unittest.TestCase):
    def test_collect(self):
        ex = ResilientExecutor(RetryPolicy(max_attempts=3),
                               CircuitBreaker(failure_threshold=99),
                               clock=lambda: 0.0, sleeper=lambda d: None)
        n = [0]
        def flaky():
            n[0] += 1
            if n[0] < 2:
                raise TransientError("x")
            return "ok"
        ex.register("f", flaky)
        ex.call("f")
        s = collect_stats(ex.records())
        self.assertEqual(s.total_calls, 1)
        self.assertEqual(s.successes, 1)
        self.assertEqual(s.total_retries, 1)

    def test_success_rate(self):
        s = ExecutionStats(total_calls=4, successes=1)
        self.assertEqual(s.success_rate(), 0.25)

    def test_empty_rate(self):
        self.assertEqual(ExecutionStats().success_rate(), 0.0)

    def test_report(self):
        self.assertIn("成功率", ExecutionStats(total_calls=1).report())


if __name__ == "__main__":
    unittest.main()
