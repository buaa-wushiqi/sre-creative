# Rex Kube Lens

Rex Kube Lens 为 Rex 中的 Kubernetes 操作打开具名观察面板。你在 zsh 里使用受支持的 `kubectl` 命令时，轻量的 shell 包装器识别资源；Rex Lua 动作在当前标签页旁打开或复用观察面板。面板显示资源状态、日志或发布进度，并以 `focus=false` 创建，让你继续在原终端输入。它不会自动打开节点调试 shell；需要主动运行对应动作。

## 安装

需要 Rex、zsh、Python 3.9+、`kubectl`，以及能访问目标集群的 kubeconfig。Python dispatcher 只使用标准库，从仓库源码直接运行，无需 `pip install`。当前插件位于 `feat/rex-kube-lens` 分支：

```sh
git clone --branch feat/rex-kube-lens https://github.com/buaa-wushiqi/sre-creative.git ~/sre-creative
```

如果已有仓库检出，请切换到该分支。下文的 `~/sre-creative` 请替换为你的实际路径。

### 加载 Rex 动作

使用 [Amber](https://github.com/rawnly/amber#-install) 时，在 `~/.config/rex/init.lua` 的 `amber.setup` 配置中加入本地路径插件：

```lua
local amber = dofile(os.getenv("HOME") .. "/.local/share/rex/amber/amber.lua")

amber.setup({
  plugins = {
    {
      "buaa-wushiqi/sre-creative",
      path = os.getenv("HOME") .. "/sre-creative/rexkube",
      main = "rexkube",
    },
  },
})
```

如果已有 `amber.setup`，只需把插件条目加入现有的 `plugins`。Amber 的 `path` 和传给插件的 `ctx.module_dir` 都指向 `rexkube` 子项目根目录；本地路径插件不会由 Amber 安装或更新。Amber 若安装在其他位置，请相应调整 `dofile` 路径。

不使用 Amber 时，也可在 `~/.config/rex/init.lua` 直接加载：

```lua
local root = os.getenv("HOME") .. "/sre-creative/rexkube"
package.path = root .. "/rex/lua/?.lua;" .. root .. "/rex/lua/?/init.lua;" .. package.path
require("rexkube").setup({})
```

修改 Rex 配置后运行：

```sh
rex config check
rex config reload
```

### 启用 zsh 包装器

Lua 动作负责 Rex 面板；zsh 包装器负责在调用 `kubectl` 时获取实际参数。Rex 终端事件不会提供可靠的完整命令行，因此需要在将要执行命令的 zsh 中启用包装器。在 `~/.zshrc` 中加入：

```zsh
source "$HOME/sre-creative/rexkube/shell/rexkube.zsh"
alias kdp='kubectl describe pod'  # 如果尚未定义 kdp
```

把 `source` 放在 `.zshrc` 中其他初始化代码之后，避免后续定义的 `kubectl` 函数覆盖包装器。然后新开一个 Rex zsh 终端，或在当前终端重新读取 `.zshrc`。包装器会把已展开的 `kubectl` 参数交给相邻的 `bin/rexkube-dispatch`，再由 dispatcher 请求 Rex 动作打开面板。原始 `kubectl` 命令仍在当前终端执行，其退出码保持不变。面板请求在后台运行，不会让集群查询阻塞原命令。

包装器只在原生 Rex 面板内的交互式 zsh 中启用；tmux、Herdr 和普通终端会跳过。如果你已有名为 `kubectl` 的 shell 函数，插件不会覆盖它，`REXKUBE_SHELL_STATUS` 会显示 `skipped_existing_kubectl_function`。找不到 Rex 或 dispatcher 时，原始 `kubectl` 仍照常执行。可在 source 前设置 `REXKUBE_DISABLE=1` 停用观察，或用 `REXKUBE_DISPATCH_BIN` 指向其他 dispatcher 可执行文件。插件自己打开的面板会设置 `REXKUBE_AUTOPANEL=1`，避免循环触发。

## 触发规则

插件只对可明确识别的单个资源自动打开观察面板：

| 时机 | 例子 | 观察内容 |
| --- | --- | --- |
| 命令执行前 | `kubectl exec -it POD -- sh` | Pod 状态和日志；交互命令仍在原终端运行 |
| 命令执行前 | `kubectl debug node/NODE ...` | 节点状态和该节点的 Pod 列表；交互命令仍在原终端运行 |
| 命令执行前 | `kubectl logs -f POD` | Pod 状态；原日志流仍在原终端运行 |
| 命令成功后 | `kdp POD`、`kubectl get pod POD`、`kubectl logs POD` | 该 Pod 的状态与日志观察面板 |
| 命令成功后 | `kubectl get deployment NAME`、`kubectl describe deployment NAME` | 该资源的状态观察面板 |
| 命令成功后 | `kubectl rollout restart deployment/NAME`、`kubectl rollout undo deployment/NAME` | 发布进度观察面板；也支持 StatefulSet 和 DaemonSet |
| 命令成功后 | `kubectl scale deployment/NAME --replicas=N` | 发布进度观察面板；也支持 StatefulSet |
| 命令成功后 | `kubectl apply -f FILE` | 仅在能解析出单个 Pod、Deployment、StatefulSet 或 DaemonSet 时打开对应观察面板 |

通用列表查询、选择器查询和无法明确对应单个资源的命令不会触发面板。`rexkube_observe` 是包装器调用的观察动作。Pod 观察包含 `kubectl get pod NAME --watch -o wide` 和跟随最近日志；其他资源使用 `kubectl get KIND NAME --watch -o wide`，发布观察使用 `kubectl rollout status KIND/NAME --watch=true --timeout=5m`。节点观察包含节点状态和该节点的 Pod 列表。观察面板以 `focus=false` 打开，不夺走原终端焦点。

### 主动打开节点调试 shell

插件不会因普通 `kubectl` 命令而额外启动节点调试 shell。需要时，在 Rex zsh 中明确运行：

```sh
rexkube-node NODE
```

它请求 `rexkube_node_shell` 动作，先打开或复用节点观察面板，再打开或聚焦 `kubectl debug node/NODE -it --image=busybox:1.36.1 -- /bin/sh` 面板。这个 shell 运行在 `kubectl debug` 启动的调试容器内。可以在 Amber 插件条目里设置 `opts = { node_image = "你的镜像" }`，或直接加载时调用 `setup({ node_image = "你的镜像" })`。这需要相应的集群权限；只有显式调用 `rexkube-node` 或动作才会尝试打开调试容器。`rexkube-node` 会同步报告参数、环境或 Rex 动作错误，并返回非零状态；自动观察请求在后台静默执行，不改变原始 `kubectl` 的退出码。

## 行为与边界

观察面板按来源标签页、Kubernetes context、适用时的 namespace、资源和用途区分。再次对同一资源运行相同操作时，插件复用该标签页仍在运行的面板；若旧面板已退出，则打开新面板。面板执行的是只读观察命令；原来的 `kubectl` 操作仍由你的 shell 执行。节点调试 shell 仅在显式动作中打开。

dispatcher 优先使用命令中的 `--context`、`-n`/`--namespace` 和 `--kubeconfig`；没有显式指定时，从运行该命令的 zsh 环境及 kubeconfig 解析当前 context 和默认 namespace。context 名称可以包含空格，例如 `kubectl --context 'team west' -n payments get pod web-0`。

包装器只向 Rex 动作显式转发经过校验的客户端环境变量：`PATH`、`HOME`、`KUBECONFIG`、`AWS_PROFILE`、`AWS_REGION`、`AWS_CONFIG_FILE`、`AWS_SHARED_CREDENTIALS_FILE`、`GOOGLE_APPLICATION_CREDENTIALS` 和 `AZURE_CONFIG_DIR`。显式 `--kubeconfig` 优先于 shell 中的 `KUBECONFIG`；kubeconfig、HOME 和凭据文件路径会转换为绝对路径，`KUBECONFIG` 的多个路径会保留。插件传递这些文件的位置和配置名，不读取凭据内容。未设置 `KUBECONFIG` 时，面板会在转发的 `HOME` 下查找默认 kubeconfig；若 `HOME` 也未设置，则沿用 Rex 服务器进程的默认环境。面板复用键包含来源标签页、context、适用时的 namespace、资源、用途及上述配置身份，避免切换集群或身份后误用旧面板。

`kdp` 在本项目中指 `kubectl describe pod`。插件不会覆盖你已有的 `kdp`；上面的别名展开后会经过 `kubectl` 包装器。已有的 `kubectl` 函数会使插件跳过安装包装器；在 source 之后重新定义 `kubectl` 函数也会覆盖它。通过 `command kubectl ...`、`/绝对路径/kubectl ...`，或在其他程序中启动 `kubectl`，同样不会经过 zsh 包装器。如果你的 `kdp` 是其他函数或可执行文件，它是否触发观察取决于它是否调用被包装的 `kubectl` 函数。

插件只处理与 Rex 服务器位于同一主机的终端面板。远端主机面板的工作目录和 kubeconfig 不能当作服务器本地路径使用；插件会拒绝这类面板。若 Rex 未提供面板或服务器的 `host_id`，也会拒绝打开观察面板。

## 验证

在仓库根目录运行本地测试：

```sh
PYTHONPATH=rexkube python3 -m unittest discover -s rexkube/tests -v
lua5.1 rexkube/tests/test_plugin.lua
```

Python/zsh 测试使用假的 `kubectl` 和 Rex 命令，Lua 测试使用 Rex API stub，不需要连接集群。

当前云环境没有可运行的 Rex 或 Kubernetes 集群，因此无法在真实 Rex 中验证面板布局和集群查询。安装后先运行 `rex config check`，并在测试集群中试用观察动作。
