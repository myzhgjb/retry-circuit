# retry-circuit — Agent 工具调用的弹性执行层

## 1. 项目介绍

Agent 调用外部工具时，网络抖动、服务暂时不可用是常态。没有弹性层，Agent 要么一失败就放弃，要么无限重试打爆依赖。retry-circuit 聚焦"重试 + 退避 + 熔断"三件套：对瞬时故障做指数退避重试，对永久故障立即失败，对持续失败熔断以快速失败避免雪崩。纯 Python 标准库实现，时间源和睡眠函数可注入，测试完全确定性、零真实等待。

**参考项目**：[langchain-ai/langgraph](https://github.com/langchain-ai/langgraph) —— LangChain 团队的状态机 Agent 编排框架，强调 durable execution、checkpoint 与失败恢复。本项目从中汲取"Agent 执行必须能容忍失败并恢复"的理念，但完全重写为一个零依赖的弹性执行单点组件，不复用其代码。

## 2. 核心架构

```
Agent 工具调用
      │
      ▼
┌──────────────────────────────────────┐
│ ResilientExecutor.call(name)         │
│  1. CircuitBreaker.before_call()      │ ← 熔断检查: OPEN 则快速失败
│  2. for attempt in max_attempts:      │
│       fn()                            │
│         成功 → on_success → 返回       │
│         永久故障 → 立即失败             │
│         瞬时故障 → 退避 → on_failure    │
│  3. 耗尽重试 → FAILURE                 │
└──────────────────────────────────────┘
      │
      ▼
  CallRecord (outcome / attempts / total_delay / error)
```

关键设计取舍：
- **故障分类**：TransientError 可重试、PermanentError 不可重试、其他异常按永久处理，避免对确定性错误做无意义重试。
- **注入时钟/睡眠**：`clock` 和 `sleeper` 可替换，测试里用假时钟推进时间、假睡眠累积退避序列，无需 `time.sleep` 真实等待。
- **熔断三态**：CLOSED → OPEN → HALF_OPEN → CLOSED，冷却期后放一次试探调用，成功则闭合、失败则重新打开。

## 3. 目录结构

```
retry-circuit/
├── src/
│   ├── __init__.py
│   └── retry_circuit.py    # 全部核心实现 (~230 行)
├── tests/
│   ├── __init__.py
│   ├── test_retry_circuit.py # 20 项 unittest 断言
│   └── make_screenshots.py
├── screenshots/
│   ├── 01-demo-output.png
│   └── 02-test-result.png
├── README.md
└── .gitignore
```

## 4. 运行过程（真实实测输出）

测试：
```bash
$ python -m unittest discover -s tests
Ran 20 tests in 0.001s
OK
```

Demo（节选）：
```bash
$ python src/retry_circuit.py
==============================================================
retry-circuit 演示: 重试 + 指数退避 + 熔断
==============================================================
--- 场景 1: 瞬时故障重试后成功 ---
[SUCCESS ] flaky_tool     尝试=3 退避=0.030s 第 3 次成功
   实际退避序列: [0.01, 0.02]

--- 场景 2: 永久故障不重试 ---
[FAILURE ] bad_input      尝试=1 退避=0.000s 永久故障: 参数非法, 不重试

--- 场景 3: 持续失败触发熔断 ---
[FAILURE ] broken_tool    尝试=3 退避=0.030s 瞬时故障: 服务不可用
[REJECTED] broken_tool    尝试=0 退避=0.000s 熔断器打开, 快速失败
   熔断器状态: open, 连续失败: 3

--- 场景 5: 冷却后半开恢复 ---
[SUCCESS ] healthy_tool   尝试=1 退避=0.000s 稳定返回
   熔断器状态: closed
调用统计: {'success': 2, 'failure': 2, 'rejected': 3}
```

## 5. 截图说明

- `screenshots/01-demo-output.png`：5 组场景的真实运行输出，展示重试、永久故障、熔断、快速失败与恢复。
- `screenshots/02-test-result.png`：`python -m unittest discover -s tests` 的真实结果。

## 6. 与参考项目的差距 + 许可

LangGraph 是完整的图状态机编排框架，支持 checkpoint 持久化、人在环、子图、流式执行。本项目刻意做减法：
- **单点组件**：只做弹性执行，不管编排、状态和持久化。
- **内存熔断状态**：熔断计数存在内存，进程重启后丢失，无分布式共享。
- **无 jitter**：退避是纯指数，未加入随机抖动（生产环境建议加）。

适合做 Agent 工具调用的弹性教学样例或轻量中间件。

**许可证**：MIT License.
