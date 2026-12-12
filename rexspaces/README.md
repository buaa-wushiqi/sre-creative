# Rex Project Spaces

Rex Project Spaces 把正在运行的 Rex 标签页按项目归入会话。执行“归入当前标签页”时，插件检查该标签页所有终端面板的 Git 根目录，找到或创建项目会话，并把整个标签页移过去。需要整理散落在多个会话中的同一项目时，可以先预览候选，再确认汇集。

移动使用 Rex 的 `session.transfer_window`：终端和其中的进程继续运行，window ID 和 block ID 保持不变。插件是纯 Lua 实现，不需要 Python、zsh hook 或数据库。

## 安装

需要支持 `session.transfer_window` 的 Rex（API revision 22 或更新版本；Rex preview.25 已包含该接口）。`git` 用于识别项目根目录；没有 Git 或当前目录不在仓库内时，插件使用当前工作目录作为空间标识。Git 查询在 Rex 服务器所在主机上运行，因此插件只处理该主机的终端面板；远端主机的面板会被拒绝或从汇集候选中跳过。Amber 只用于加载插件，也可以直接从 Rex 配置加载 Lua 模块。

当前插件位于 `feat/rex-project-spaces` 分支：

```sh
git clone --branch feat/rex-project-spaces https://github.com/buaa-wushiqi/sre-creative.git ~/sre-creative
```

如果已有仓库检出，请切换到该分支。以下示例以 `~/sre-creative` 为检出路径；使用其他目录时请替换路径。

### 通过 Amber 加载

按照 [Amber 安装说明](https://github.com/rawnly/amber#-install)安装后，在 `~/.config/rex/init.lua` 的 `amber.setup` 配置中加入本地路径插件：

```lua
local amber = dofile(os.getenv("HOME") .. "/.local/share/rex/amber/amber.lua")

amber.setup({
  plugins = {
    {
      "buaa-wushiqi/sre-creative",
      path = os.getenv("HOME") .. "/sre-creative/rexspaces",
      main = "rexspaces",
    },
  },
})
```

如果配置中已有 `amber.setup`，只需把插件条目加入现有的 `plugins`。`path` 应指向 `rexspaces` 子项目根目录；Amber 传给插件的 `ctx.module_dir` 也指向这个目录。本地 `path` 插件由你的 Git 检出提供，Amber 不会安装或更新它。若 Amber 安装在其他位置，请调整 `dofile` 路径。

### 直接加载

不使用 Amber 时，在 `~/.config/rex/init.lua` 加入：

```lua
local root = os.getenv("HOME") .. "/sre-creative/rexspaces"
package.path = root .. "/rex/lua/?.lua;" .. root .. "/rex/lua/?/init.lua;" .. package.path
require("rexspaces").setup({})
```

配置好后检查并重新加载 Rex 配置：

```sh
rex config check
rex config reload
```

## 使用

在 Rex 的动作列表中运行：

- **`rexspaces_file_current`**：检查当前标签页所有终端面板的目录，将整个标签页归入共同的项目会话；如果已经在目标会话中则无需移动。面板目录无法读取、属于远端主机，或一个标签页内的面板属于不同项目时，会报错且不移动。
- **`rexspaces_gather_project`**：查找与当前标签页属于同一项目的窗口。Rex 原生选择框显示项目目录和候选数量，需要选择“Move”才会移动；选择“Cancel”不会改动会话。含有远端主机或不同项目面板的标签页会跳过，避免把不相关的进程一起移走。

默认不占用快捷键。如果想为“归入当前标签页”绑定按键，可在 Amber 插件条目中加入 `opts = { key = "ctrl+shift+g" }`，或在直接加载时调用 `setup({ key = "ctrl+shift+g" })`。请选一个与你现有 Rex 键位不冲突的按键。

### 从命令行预览

无交互调用 `rexspaces_gather_project` 时，默认只返回预览结果，包括候选窗口 `windows` 和跳过原因 `excluded`；只有传入 `confirm=true` 才执行移动。先用 `rex session ls` 找到当前项目会话的 ID，再明确指定该会话：

```sh
rex session ls
rex do -s SESSION_ID rexspaces_gather_project
rex do -s SESSION_ID rexspaces_gather_project confirm=true
```

将 `SESSION_ID` 替换为实际 ID。指定会话很重要：如果当前 shell 所在的标签页之前被移动过，它的 `REX_SESSION` 环境变量仍可能指向旧会话。无交互调用以该会话当前活动的标签页确定项目；在 Rex 动作列表里调用时，以你聚焦的标签页确定项目。

这些动作操作 Rex 会话和标签页，不会重新运行其中的命令。插件只在同一台 Rex 服务器的会话间移动窗口，不能跨服务器或主机迁移进程。移动的是**整个标签页**，不是其中一个面板；如果标签页里有多个面板，它们会一起移动。

Rex 在移动后保留进程和 block ID，但已经运行的进程不会重读环境变量。因此，进程启动时获得的 `REX_SESSION` 仍是旧会话 ID；从移动后的 shell 运行 `rex do` 等命令时，也可能选到旧会话。最方便的操作入口是 Rex 动作列表；从命令行调用时应明确指定新会话 ID。

## 验证与限制

在仓库根目录运行 `lua5.1 rexspaces/tests/test_rexspaces.lua` 可验证动作注册、项目匹配、预览和窗口移动逻辑。

当前云环境没有可运行的 Rex 实例，尚不能在真实 Rex 中验证窗口移动和动作界面。安装后先运行 `rex config check`，再在一个可随时移回的标签页上试用动作。插件不会在切换目录时自动移动标签页，也不会自动销毁空会话。
