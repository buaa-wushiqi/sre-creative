# SRE TwinLab

SRE TwinLab 是一个可重放的故障决策实验室。它用服务依赖图、每分钟流量、容量、延迟、故障时间线和恢复动作构建一个简化的数字孪生，在**相同故障与流量条件下**比较运维策略的用户影响、SLO 错误预算和基础设施成本。分析离线完成，不连接或修改生产系统。

## 为什么做它

事件中最直观的动作未必最好。扩容当前故障服务可能需要较多副本；切到备用服务起效快，却可能把请求转移到即将故障的区域。TwinLab 在执行前把这些不同后果显式算出来，保留完整的分钟级结果，让团队能复盘为什么选择某个策略。

示例 `scenarios/checkout.json` 包含 `edge → catalog → inventory` 和 `edge → checkout → payments` 两条依赖路径。第 10～35 分钟 `inventory` 丢失 80% 容量；备用 `inventory_backup` 在第 25～45 分钟有 12% 错误率。三种策略是只观察、第 15 分钟扩容，以及第 15 分钟切备用。备用服务的潜在故障使简单的即时切换不一定是最佳方案。

## 用 Python 运行

需要 Python 3.11+；模拟器只使用 Python 标准库。从仓库根目录执行：

```bash
python3 -m twinlab validate twinlab/scenarios/checkout.json
python3 -m twinlab simulate twinlab/scenarios/checkout.json --actions twinlab/scenarios/scale_actions.json -o scale.json
python3 -m twinlab compare twinlab/scenarios/checkout.json -o comparison.json
python3 -m twinlab optimize twinlab/scenarios/checkout.json --max-actions 2 -o recommendation.json
python3 -m twinlab report twinlab/scenarios/checkout.json -o twinlab-report.html
```

打开生成的 `twinlab-report.html` 可以查看独立的可视报告；报告不加载外部脚本或 CDN。运行 `python3 -m twinlab demo` 可直接用内置场景生成报告。`simulate`、`compare`、`optimize` 默认将 JSON 写到标准输出，适合脚本与 CI。

## 用 Docker Compose 运行

Compose 只运行本地 Python 模拟器；容器没有网络、密钥或生产系统权限。从仓库根目录执行：

```bash
docker compose -f twinlab/compose.yaml build
docker compose -f twinlab/compose.yaml run -T --rm lab validate /app/twinlab/scenarios/checkout.json
docker compose -f twinlab/compose.yaml run -T --rm lab compare /app/twinlab/scenarios/checkout.json > comparison.json
docker compose -f twinlab/compose.yaml run -T --rm lab optimize /app/twinlab/scenarios/checkout.json > recommendation.json
docker compose -f twinlab/compose.yaml run -T --rm lab report /app/twinlab/scenarios/checkout.json -o - > twinlab-report.html
```

自定义场景可从标准输入传入，不需要放宽本地文件权限或挂载目录：

```bash
cat my-scenario.json | docker compose -f twinlab/compose.yaml run -T --rm lab validate -
cat my-scenario.json | docker compose -f twinlab/compose.yaml run -T --rm lab report - -o - > my-report.html
```

## 场景与结果

场景 JSON 包括 `duration_minutes`、`traffic_per_minute`、`slo_target`、`root_service`、`services`、`faults` 和可选的 `name`、`strategies`。每个服务定义副本数、单副本容量、基础延迟、每小时副本成本与依赖；`failover_targets` 明确允许的备用服务。故障可以降低容量、提高错误率或放大延迟。动作支持扩容和切备用，在指定分钟起生效。先运行 `validate`，再使用自己的场景。

结果中每分钟的可用性、延迟、失败请求数和服务指标可追溯到输入。摘要包括总流量、失败请求、总体可用性、允许的错误预算、错误预算消耗倍数、基础设施成本与恢复时间。`optimize` 在有限候选动作中搜索，给出非支配策略集合和推荐理由，便于把成本与用户影响一起讨论。

TwinLab 是确定性决策辅助模型，不能替代真实演练。它没有建模排队分布、跨区域网络抖动、自动扩容延迟、重试风暴、数据一致性或真实客户价值；运行前应根据业务观测数据校准容量、流量、故障和成本参数。推荐方案只是反事实估计，不会部署到集群。
