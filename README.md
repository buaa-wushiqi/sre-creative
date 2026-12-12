# sre-agent

一个本地优先的 SRE 事件分析原型。它读取指标样本，检测异常，把同一服务在短时间内出现的信号关联成事件，并输出证据、可能原因和排障建议。首版不需要云账号、监控平台或模型密钥；建议仅供人工核查，不会自动修改生产系统。

## 快速开始

需要 Python 3.11 或更新版本，无运行时第三方依赖。

```bash
python3 -m sre_agent examples/metrics.json
python3 -m unittest discover -s tests -v
```

输出 JSON 报告到文件：

```bash
python3 -m sre_agent examples/metrics.json --output /tmp/sre-report.json
```

也可以从标准输入读取：

```bash
cat examples/metrics.json | python3 -m sre_agent -
```

在 CI 中使用 `--fail-on-incident`，发现事件时返回退出码 `2`；无事件返回 `0`，输入错误返回 `1`。

## 输入与输出

输入是一个 JSON 对象，包含 `samples` 数组：

```json
{
  "samples": [
    {"timestamp": "2026-12-12T10:00:00Z", "service": "checkout", "metric": "latency_ms", "value": 180},
    {"timestamp": "2026-12-12T10:01:00Z", "service": "checkout", "metric": "error_rate", "value": 0.12}
  ]
}
```

`timestamp` 使用带时区的 ISO 8601 时间；`service` 是服务名称；`metric` 支持 `latency_ms`（毫秒）、`error_rate`（0 到 1 的比例）和 `cpu_percent`（0 到 100 的百分数）；`value` 是有限数字。示例文件包含正常基线和一次 `checkout` 异常。

输出包含 `summary` 和 `incidents`。每个事件会列出服务、级别、开始时间、触发证据、可能原因及建议。Agent 会同时使用历史基线与绝对阈值，支持样本不足时的冷启动检测，并关联同一服务临近的异常。它不会把相关性当成已证实的根因。

## 接入其他数据源

`sre_agent.sources.MetricSource` 定义了简单的 `read() -> dict` 接口。新适配器只需返回上述 JSON 结构，再调用 `sre_agent.core.analyze(payload)`；检测逻辑与采集方式分离。当前内置 JSON 文件及标准输入适配器。接入 Prometheus 等监控平台时可以新增适配器，不必改动分析接口。

## 范围

这是用于开发和演示的初版规则引擎，不采集实时指标、不执行修复动作，也不依赖外部 AI 服务。用于生产环境前，需要接入真实数据源，按业务 SLO 调整规则，并验证告警的误报率。
