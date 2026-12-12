# SRE Agent for Cloud Native PostgreSQL

> **New branch experiment:** [TwinLab](twinlab/README.md) explores SRE recovery strategies with a deterministic service digital twin, fault injection, SLO budgets, and counterfactual comparisons.

一个面向云原生 PostgreSQL 的本地优先诊断与受控自愈项目。Agent 从数据库视图采集事实，形成可追溯的诊断与操作计划；可选的开源 [Codex CLI](https://github.com/openai/codex) 运行时负责解释证据和补充排障假设。模型输出不会直接执行数据库操作。真正的修复动作由固定的动作目录、目标指纹和执行前的实时校验约束。

## 能做什么

- **采集**：PostgreSQL 活动会话、连接数、锁阻塞、长查询、空闲事务、数据库大小与复制状态；可选采集 Kubernetes Pod 状态。
- **诊断**：确定性的规则先给出结构化发现、证据及建议；`--codex` 可调用 Codex CLI 为人提供补充分析。
- **自愈**：针对明确的阻塞者生成有限动作。执行时必须指定计划文件、动作 ID 和 `--apply`，并重新检查目标会话与阻塞关系。
- **技能**：随仓库提供锁风暴、连接耗尽、复制延迟、存储压力、慢查询、Pod 抖动等排障手册，CLI 可列出与查看。
- **可部署**：Docker Compose 启动 PostgreSQL 16 演示环境和按需运行的 Agent 容器；无需外部数据库即可验证采集与诊断。

本项目提供的是可验证的工程框架和一组有限自愈动作。生产环境启用前，仍应按业务 SLO、权限模型及故障演练结果调整阈值和流程。

| 命令 | 用途 |
| --- | --- |
| `doctor` | 检查 Python、Codex、kubectl 和数据库连通性 |
| `snapshot` | 采集数据库及可选 Kubernetes 的 JSON 快照 |
| `diagnose` | 对在线数据库或 `--snapshot FILE` 做规则诊断，可加 `--codex` |
| `plan` | 从在线状态或快照生成有限动作及风险说明 |
| `heal` | 选择计划中的一个动作，带 `--apply` 才执行 |
| `skill list/show` | 查看排障技能目录与完整手册 |
| `metrics` | 兼容原有 JSON 指标样本分析 |

CLI 成功返回 `0`，输入或执行错误返回 `1`；`metrics --fail-on-incident` 发现事件返回 `2`，Codex 补充诊断失败返回 `3`，规则诊断仍会输出。

## 5 分钟本地运行（Docker Compose）

需要 Docker 和 Docker Compose。先准备本地密码，`.env` 已被 Git 忽略：

```bash
cp .env.example .env
# 编辑 .env，把 POSTGRES_PASSWORD 改成你自己的本地密码
docker compose up -d postgres
docker compose build agent
docker compose run -T --rm agent doctor
```

在使用企业代理证书的环境里，如果镜像内下载阶段报 TLS 信任错误，可用 BuildKit secret 传入已有 CA：`docker build --secret id=proxy_ca,src="$CODEX_PROXY_CERT" -t sre-agent-agent:local .`。镜像不会持久化该证书，仍会校验 HTTPS 和 kubectl 的 SHA-256。

`postgres` 的端口默认不发布到宿主机。Agent 容器通过 Compose 内部网络访问它，`DATABASE_URL` 已在 Compose 中配置。用下面的命令完成一次诊断闭环：

```bash
docker compose run -T --rm agent snapshot > snapshot.json
docker compose run -T --rm agent diagnose > diagnosis.json
docker compose run -T --rm agent plan > plan.json
docker compose run -T --rm agent skill list
docker compose run -T --rm agent skill show postgres-lock-storm
```

刚启动的空数据库通常没有故障，因此计划可能没有可执行动作。以下演示只影响 Compose 内的 `sre_demo` 数据库：

```bash
docker compose exec -T postgres psql -U postgres -d sre_demo < examples/pg_demo.sql
```

在**终端 A** 打开 `docker compose exec postgres psql -U sre_demo_app -d sre_demo`，输入 `BEGIN;` 和 `UPDATE sre_demo_lock SET value = value + 1 WHERE id = 1;`，让会话保持打开。约 65 秒后，在**终端 B** 用同样的命令打开 SQL 终端，执行同一条 `UPDATE`；它会等待终端 A 的锁。在**终端 C** 运行 `docker compose run -T --rm agent plan > plan.json`。计划应包含对终端 A 的空闲事务终止动作。可以通过 `python3 -c 'import json; print([(a["id"], a["kind"], a["target_pid"]) for a in json.load(open("plan.json"))["actions"]])'` 查看动作 ID。演示结束后可用 `docker compose down` 停止容器；`docker compose down -v` 还会删除演示数据库卷。

计划文件里有动作 ID 和指纹。确认目标、风险及业务影响后，显式执行一个动作：

```bash
docker compose run -T --rm \
  -v "$PWD/plan.json:/input/plan.json:ro" \
  agent heal --plan /input/plan.json --action-id ACTION_ID --apply
```

`plan` 命令用于预览；`heal` 必须带 `--apply` 才会执行。执行前会重新读取数据库状态，目标变化或前提失效则拒绝操作。`plan.json` 与诊断输出可能含会话元数据，按运维记录管理，避免公开传播。

## 使用 Codex 运行时

镜像包含固定版本的开源 `@openai/codex` CLI。确定性诊断无需模型凭据；需要模型补充解释时，在本地 `.env` 设置 `OPENAI_API_KEY`，再运行：

```bash
docker compose run -T --rm agent diagnose --codex
```

Codex 以只读沙箱运行，输出结构化建议。它没有自愈动作的执行权限。没有凭据时，省略 `--codex` 即可完成采集、规则诊断、计划与受控修复。也可以在宿主机安装 Codex CLI 并配置其正常认证方式。

## 直接用 Python

需要 Python 3.11+。在仓库目录中安装并运行测试：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python -m unittest discover -s tests -v
```

把 `DATABASE_URL` 设置为 PostgreSQL 连接串后，运行 `.venv/bin/sre-agent doctor`、`snapshot`、`diagnose` 或 `plan`。也可逐次传入 `--dsn`，例如 `.venv/bin/sre-agent snapshot --dsn 'host=localhost port=5432 dbname=postgres user=sre_agent'`。密码优先使用 `PGPASSWORD` 或 libpq 支持的安全凭据机制，不要放进命令行参数或提交到仓库。

使用 Kubernetes 采集时，本机需有 `kubectl` 和可用的只读 kubeconfig：

```bash
.venv/bin/sre-agent snapshot --k8s-namespace default --k8s-selector app=postgres
```

Compose 镜像内也包含经过发布方 SHA-256 校验的 `kubectl`，但默认不挂载集群凭据。需要容器访问集群时，应显式提供只读 kubeconfig 和对应网络访问。数据库采集本身不依赖 Kubernetes。

## 安全边界

生产只读诊断账号可授予 `pg_monitor`；执行受控取消或终止会话的账号还需 `pg_signal_backend`。演示 Compose 使用 PostgreSQL 自带管理员账号，方便本地验证；不要直接套用到生产环境。Agent 不执行模型生成的 SQL，不自动提交修复动作。数据库连接、Codex 认证及 Kubernetes 凭据由部署者提供。

CLI 保留原有的指标样本演示：`python3 -m sre_agent examples/metrics.json`。更多组件和信任边界见 [架构说明](docs/architecture.md)。
