"""retry-circuit: Agent 工具调用的弹性执行层 (重试 + 退避 + 熔断).

聚焦一个明确能力: 当 Agent 调用不稳定工具时, 用指数退避重试瞬时故障,
用熔断器在持续失败时快速失败避免雪崩, 并记录每次调用的状态与统计.

纯 Python 标准库实现, 无第三方依赖. 时间源可注入, 便于确定性测试.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional


class CallOutcome(Enum):
    SUCCESS = "success"
    FAILURE = "failure"
    REJECTED = "rejected"   # 熔断打开, 快速失败
    RETRY = "retry"         # 一次重试


class CircuitState(Enum):
    CLOSED = "closed"       # 正常
    OPEN = "open"           # 熔断, 拒绝所有调用
    HALF_OPEN = "half_open" # 半开, 试探恢复


class TransientError(Exception):
    """可重试的瞬时故障."""


class PermanentError(Exception):
    """不可重试的永久故障."""


@dataclass
class RetryPolicy:
    """重试策略: 最大尝试次数 + 指数退避."""

    max_attempts: int = 3
    base_delay: float = 0.01
    multiplier: float = 2.0
    max_delay: float = 1.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts 至少为 1")

    def delay_for(self, attempt: int) -> float:
        """第 attempt 次失败后的退避时长 (attempt 从 1 起)."""
        d = self.base_delay * (self.multiplier ** (attempt - 1))
        return min(d, self.max_delay)


@dataclass
class CircuitBreaker:
    """熔断器: 连续失败达阈值后打开, 冷却后半开试探."""

    failure_threshold: int = 3
    cooldown: float = 0.05
    half_open_max: int = 1
    state: CircuitState = CircuitState.CLOSED
    failures: int = 0
    successes: int = 0
    opened_at: Optional[float] = None
    half_open_calls: int = 0

    def before_call(self, now: float) -> Optional[str]:
        """调用前检查, 返回拒绝理由或 None."""
        if self.state == CircuitState.OPEN:
            if now - (self.opened_at or 0) >= self.cooldown:
                self.state = CircuitState.HALF_OPEN
                self.half_open_calls = 0
            else:
                return "熔断器打开, 快速失败"
        if self.state == CircuitState.HALF_OPEN:
            if self.half_open_calls >= self.half_open_max:
                return "半开状态试探次数已满"
            self.half_open_calls += 1
        return None

    def on_success(self) -> None:
        if self.state == CircuitState.HALF_OPEN:
            self.state = CircuitState.CLOSED
            self.failures = 0
            self.successes += 1
        elif self.state == CircuitState.CLOSED:
            self.failures = 0
            self.successes += 1

    def on_failure(self, now: float) -> None:
        self.failures += 1
        if self.failures >= self.failure_threshold:
            self.state = CircuitState.OPEN
            self.opened_at = now
        elif self.state == CircuitState.HALF_OPEN:
            # 半开试探失败, 立即回到 OPEN
            self.state = CircuitState.OPEN
            self.opened_at = now

    def reset(self) -> None:
        self.state = CircuitState.CLOSED
        self.failures = 0
        self.successes = 0
        self.opened_at = None
        self.half_open_calls = 0


@dataclass
class CallRecord:
    """一次调用的完整记录."""

    name: str
    outcome: CallOutcome
    attempts: int
    total_delay: float
    result: Any = None
    error: str = ""

    def summary(self) -> str:
        detail = self.error or str(self.result) if self.outcome == CallOutcome.SUCCESS else self.error
        return (f"[{self.outcome.value.upper():8}] {self.name:<14} "
                f"尝试={self.attempts} 退避={self.total_delay:.3f}s {detail}")


class ResilientExecutor:
    """弹性执行器: 组合重试 + 退避 + 熔断."""

    def __init__(self, retry: Optional[RetryPolicy] = None,
                 breaker: Optional[CircuitBreaker] = None,
                 clock: Callable[[], float] = time.monotonic,
                 sleeper: Callable[[float], None] = time.sleep) -> None:
        self.retry = retry or RetryPolicy()
        self.breaker = breaker or CircuitBreaker()
        self._clock = clock
        self._sleep = sleeper
        self._records: List[CallRecord] = []
        self._tools: Dict[str, Callable[[], Any]] = {}

    def register(self, name: str, fn: Callable[[], Any]) -> None:
        self._tools[name] = fn

    def records(self) -> List[CallRecord]:
        return list(self._records)

    def stats(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for r in self._records:
            out[r.outcome.value] = out.get(r.outcome.value, 0) + 1
        return out

    def call(self, name: str) -> CallRecord:
        fn = self._tools.get(name)
        if fn is None:
            rec = CallRecord(name, CallOutcome.FAILURE, 0, 0.0, error="工具未注册")
            self._records.append(rec)
            return rec

        reject = self.breaker.before_call(self._clock())
        if reject:
            rec = CallRecord(name, CallOutcome.REJECTED, 0, 0.0, error=reject)
            self._records.append(rec)
            return rec

        attempts = 0
        total_delay = 0.0
        last_error = ""
        while attempts < self.retry.max_attempts:
            attempts += 1
            try:
                result = fn()
            except PermanentError as exc:
                last_error = f"永久故障: {exc}"
                break
            except TransientError as exc:
                last_error = f"瞬时故障: {exc}"
            except Exception as exc:
                last_error = f"未知异常: {exc}"
                break
            else:
                self.breaker.on_success()
                rec = CallRecord(name, CallOutcome.SUCCESS, attempts, total_delay, result=result)
                self._records.append(rec)
                return rec

            # 走到这里说明发生了瞬时故障
            if attempts < self.retry.max_attempts:
                d = self.retry.delay_for(attempts)
                total_delay += d
                self._sleep(d)
            self.breaker.on_failure(self._clock())

        rec = CallRecord(name, CallOutcome.FAILURE, attempts, total_delay, error=last_error)
        self._records.append(rec)
        return rec


@dataclass
class Jitter:
    """退避抖动: 避免多个 Agent 同时重试造成惊群 (thundering herd)."""

    mode: str = "full"   # none | full | equal
    seed: int = 42

    def __post_init__(self) -> None:
        if self.mode not in ("none", "full", "equal"):
            raise ValueError("mode 必须是 none/full/equal")

    def apply(self, delay: float, deterministic: bool = False) -> float:
        if self.mode == "none":
            return delay
        import random
        rnd = random.Random(self.seed)
        if self.mode == "full":
            return rnd.uniform(0, delay)
        # equal: 一半固定 + 一半随机
        return delay / 2 + rnd.uniform(0, delay / 2)


@dataclass
class ExecutionStats:
    """弹性执行的聚合统计."""

    total_calls: int = 0
    successes: int = 0
    failures: int = 0
    rejected: int = 0
    total_retries: int = 0
    total_delay: float = 0.0

    def success_rate(self) -> float:
        return self.successes / self.total_calls if self.total_calls else 0.0

    def report(self) -> str:
        return (f"调用 {self.total_calls} 次: 成功 {self.successes} / 失败 {self.failures} / "
                f"熔断拒绝 {self.rejected}, 重试 {self.total_retries} 次, "
                f"累计退避 {self.total_delay:.3f}s, 成功率 {self.success_rate():.0%}")


class FallbackChain:
    """降级回退链: 主工具失败时依次尝试备用工具."""

    def __init__(self, executor: ResilientExecutor) -> None:
        self.executor = executor
        self._chain: List[str] = []

    def add(self, name: str) -> "FallbackChain":
        self._chain.append(name)
        return self

    def run(self) -> CallRecord:
        attempts: List[str] = []
        last: Optional[CallRecord] = None
        for name in self._chain:
            rec = self.executor.call(name)
            attempts.append(name)
            if rec.outcome == CallOutcome.SUCCESS:
                rec.error = "回退链于 " + " -> ".join(attempts) + " 成功"
                return rec
            last = rec
        if last is None:
            return CallRecord("fallback", CallOutcome.FAILURE, 0, 0.0, error="回退链为空")
        last.error = "回退链全部失败: " + " -> ".join(attempts)
        return last


def collect_stats(records: List[CallRecord]) -> ExecutionStats:
    """从调用记录聚合统计."""
    s = ExecutionStats(total_calls=len(records))
    for r in records:
        if r.outcome == CallOutcome.SUCCESS:
            s.successes += 1
        elif r.outcome == CallOutcome.FAILURE:
            s.failures += 1
        elif r.outcome == CallOutcome.REJECTED:
            s.rejected += 1
        s.total_retries += max(0, r.attempts - 1)
        s.total_delay += r.total_delay
    return s


def demo() -> str:
    """运行一段可复现的演示, 返回打印文本 (用假时钟/假睡眠, 不真实等待)."""
    lines: List[str] = []
    lines.append("=" * 62)
    lines.append("retry-circuit 演示: 重试 + 指数退避 + 熔断")
    lines.append("=" * 62)

    now = [0.0]
    sleeps: List[float] = []

    def clock():
        return now[0]

    def sleeper(d):
        sleeps.append(d)
        now[0] += d

    retry = RetryPolicy(max_attempts=3, base_delay=0.01, multiplier=2.0, max_delay=1.0)
    breaker = CircuitBreaker(failure_threshold=3, cooldown=0.05, half_open_max=1)
    ex = ResilientExecutor(retry, breaker, clock, sleeper)

    calls = [0, 0, 0]

    def flaky():
        calls[0] += 1
        if calls[0] <= 2:
            raise TransientError("网络抖动")
        return "第 3 次成功"

    def always_fail():
        raise TransientError("服务不可用")

    def permanent():
        raise PermanentError("参数非法, 不重试")

    def healthy():
        return "稳定返回"

    ex.register("flaky_tool", flaky)
    ex.register("broken_tool", always_fail)
    ex.register("bad_input", permanent)
    ex.register("healthy_tool", healthy)

    lines.append("注册 4 个工具: flaky / broken / bad_input / healthy")
    lines.append("")
    lines.append("--- 场景 1: 瞬时故障重试后成功 ---")
    lines.append(ex.call("flaky_tool").summary())
    lines.append(f"   实际退避序列: {sleeps[:]}")

    lines.append("")
    lines.append("--- 场景 2: 永久故障不重试 ---")
    lines.append(ex.call("bad_input").summary())

    lines.append("")
    lines.append("--- 场景 3: 持续失败触发熔断 ---")
    for i in range(3):
        rec = ex.call("broken_tool")
        lines.append(rec.summary())
    lines.append(f"   熔断器状态: {breaker.state.value}, 连续失败: {breaker.failures}")

    lines.append("")
    lines.append("--- 场景 4: 熔断期间快速失败 ---")
    lines.append(ex.call("healthy_tool").summary())

    lines.append("")
    lines.append("--- 场景 5: 冷却后半开恢复 ---")
    now[0] += 1.0  # 推进时间超过冷却期
    lines.append(ex.call("healthy_tool").summary())
    lines.append(f"   熔断器状态: {breaker.state.value}")

    lines.append("")
    lines.append("--- 场景 6: 退避抖动 ---")
    j = Jitter(mode="equal")
    base = 0.08
    lines.append(f"  基础退避 {base}s + equal 抖动 -> {j.apply(base):.4f}s")

    lines.append("")
    lines.append("--- 场景 7: 降级回退链 ---")
    ex2 = ResilientExecutor(RetryPolicy(max_attempts=1), CircuitBreaker(failure_threshold=99),
                            clock=lambda: 0.0, sleeper=lambda d: None)
    ex2.register("primary", lambda: (_ for _ in ()).throw(TransientError("主故障")))
    ex2.register("backup", lambda: "备用成功")
    chain = FallbackChain(ex2).add("primary").add("backup")
    lines.append("  " + chain.run().summary())

    lines.append("")
    lines.append("--- 聚合统计 ---")
    lines.append("  " + collect_stats(ex.records()).report())
    lines.append("=" * 62)
    return "\n".join(lines)


# 运行本模块可直接查看完整演示输出: python src/retry_circuit.py
if __name__ == "__main__":
    print(demo())
