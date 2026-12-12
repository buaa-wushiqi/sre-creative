# Rex Kube Lens

Rex Kube Lens 是一个面向 Kubernetes 操作的 Rex 插件。在 Rex 的 zsh 终端里运行 `kubectl` 时，它按 context、namespace、资源与用途打开或复用具名 panel，让状态、日志和发布进度留在眼前。原命令继续在当前终端执行；观察 panel 不会抢走输入焦点。

例如，`kdp web-1` 会打开 Pod 状态和日志；再次查看同一个 Pod 会复用仍在运行的 panel。`kubectl rollout restart deployment/api` 会打开发布进度；`kubectl debug node/worker-1` 会显示节点状态和该节点的 Pod。需要节点调试 shell 时，明确运行 `rexkube-node worker-1`。

安装、支持的命令、配置方式和测试说明见 [Rex Kube Lens 文档](rexkube/README.md)。
