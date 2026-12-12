# Rex Ledger

Rex Ledger 是给 [Rex](https://www.superlogical.com/rex/) 终端用的本地命令记录与召回插件。它记录 Rex 中 zsh 命令的退出码、耗时和工作目录，让你从当前项目找回刚才失败的命令，或查看最近的慢命令。召回只把命令放进编辑行；按回车执行仍由你决定。

Rex Ledger 只需 Python 标准库和 zsh；数据保存在本机 SQLite，不连接外部服务。

## 功能

- **Ctrl+G 召回**：在 Rex 的 zsh 提示符输入部分命令后按 Ctrl+G，按当前目录和已输入文本查找历史记录，选择后插入编辑行。
- **Rex 动作**：打开命令面板、失败命令面板、慢命令面板。默认用 `ctrl+shift+g` 打开总面板；也可以从 Rex 的动作列表选择另外两个动作。
- **结果检索**：`list`、`pick` 和 `hub` 可按目录、关键词、失败或慢命令筛选。慢命令阈值为 2 秒。
- **本地记录**：只在原生 Rex 终端中启用 zsh hook。命令结束后异步写入 SQLite，不阻塞下一次提示符。

## 安装

需要 Rex、zsh 和 Python 3.9+。Rex 动作需要 [Amber](https://github.com/rawnly/amber) 插件管理器；只用 Ctrl+G 召回时不需要 Amber。当前代码位于 `feat/rex-command-ledger` 分支，请检出这个分支：

```sh
git clone --branch feat/rex-command-ledger https://github.com/buaa-wushiqi/sre-creative.git ~/sre-creative
python3 ~/sre-creative/rexledger/bin/rexledger --help
```

如果已有本仓库的本地检出，可以直接切换到该分支。`bin/rexledger` 从相邻源码加载 Python 包，不需要先运行 `pip install`。

在 `~/.zshrc` 中加入下面两行，然后新开一个 Rex zsh 终端：

```zsh
export REXLEDGER_BIN="$HOME/sre-creative/rexledger/bin/rexledger"
source "$HOME/sre-creative/rexledger/shell/rexledger.zsh"
```

将路径改成你的实际检出目录。hook 仅在 `REX_BLOCK` 存在、且未进入 tmux 或 Herdr 的 Rex 终端中启用。已经打开的 zsh 需要重新启动或重新读取 `.zshrc`。`REXLEDGER_KEY` 可在 source 前设置为其他 zsh `bindkey` 键位，例如 `'^R'`。

### 加入 Rex 动作

先按 [Amber 的安装说明](https://github.com/rawnly/amber#-install)安装 Amber，并在 `~/.config/rex/init.lua` 的 `amber.setup` 中加入本地路径插件：

```lua
local amber = dofile(os.getenv("HOME") .. "/.local/share/rex/amber/amber.lua")

amber.setup({
  plugins = {
    {
      "buaa-wushiqi/sre-creative",
      path = os.getenv("HOME") .. "/sre-creative/rexledger",
      main = "rexledger",
      opts = { key = "ctrl+shift+g" },
    },
  },
})
```

如果你的 Amber 安装路径不同，请调整 `dofile` 路径；如果配置已调用 `amber.setup`，只需把插件条目加入已有的 `plugins`。`path` 指向检出目录下的 `rexledger` 子项目，须与上面 zsh hook 使用同一份源码。此本地 `path` 插件不会由 Amber 安装或更新，因此检出分支后运行：

```sh
rex config check
rex config reload
```

将来该子项目进入仓库默认分支时，可以改用 Amber 的远程子目录声明 `{ "buaa-wushiqi/sre-creative", subdir = "rexledger", main = "rexledger" }`，再运行 `amber install`。当前默认分支没有此插件，应继续使用本地 `path` 声明。

Lua 配置的 `opts.key` 默认是 `"ctrl+shift+g"`；设为 `false` 可不注册快捷键。`opts.bin` 可指定另一个 `rexledger` 启动文件的绝对路径。`opts.db` 可指定一个绝对路径，使 Rex 动作打开的面板读取该数据库。若要让 zsh hook、Ctrl+G 和 Rex 动作共用自定义数据库，请在 source hook **之前**于 `~/.zshrc` 设置相同路径：

```zsh
export REXLEDGER_DB="$HOME/.local/state/rexledger/custom.sqlite3"
```

同时把 Amber 插件条目改为 `opts = { key = "ctrl+shift+g", db = os.getenv("HOME") .. "/.local/state/rexledger/custom.sqlite3" }`。两个路径必须一致；未设置时都使用默认数据库。Rex 动作名称分别是 `rexledger_open_hub`、`rexledger_open_failures` 和 `rexledger_open_slow`。

## 使用

在 Rex zsh 终端执行几条命令后，可以直接输入：

```sh
"$REXLEDGER_BIN" list --cwd "$PWD"
"$REXLEDGER_BIN" list --kind failed
"$REXLEDGER_BIN" list --kind slow --query git
"$REXLEDGER_BIN" hub --cwd "$PWD"
"$REXLEDGER_BIN" doctor
```

在命令行输入前缀后按 Ctrl+G，选择编号即可把命令放回当前编辑行；取消选择不会改动编辑行。Rex 动作打开新终端窗口，按来源终端的目录过滤记录。`hub` 展示总量、失败与慢命令计数，并能通过终端 OSC 52 请求复制所选命令到剪贴板。

默认数据库路径为 `~/.local/state/rexledger/ledger.sqlite3`（若设置了 `XDG_STATE_HOME` 则在该目录下）。设置 `REXLEDGER_DB` 可指定其他路径。数据库仅包含命令、目录、退出码、耗时、时间与 Rex block ID；不会采集命令输出或环境变量。记录器会跳过前导空格、含凭据关键词、URL 用户名密码、`curl -u`、`sshpass` 或环境变量赋值的命令，以及控制字符。过滤只能识别常见形式，输入其他明文凭据时请先在 Rex zsh 中禁用此 hook。它不会自动执行召回的命令。

## 验证与限制

在仓库根目录运行：

```sh
PYTHONPATH=rexledger python3 -m unittest discover -s rexledger/tests -v
lua rexledger/tests/test_plugin.lua
```

Lua 测试用 Rex API stub 验证动作注册、参数和重复加载。这里没有可运行的 Rex 实例，因此 Rex 动作、键位和窗口行为还需要在真实 Rex 中执行 `rex config check` 并手动验证。SQLite 记录只依赖本机文件，换机器时不会自动同步。
