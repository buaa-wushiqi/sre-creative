-- Run from the repository root: lua5.1 rexkube/tests/test_plugin.lua
-- A small Rex server model lets us test the plugin without Rex or Kubernetes.
local plugin_root = arg[1] or "rexkube"
local lua_dir = plugin_root .. "/rex/lua"
package.path = lua_dir .. "/?.lua;" .. lua_dir .. "/?/init.lua;" .. package.path

local TERMINAL = "com.superlogical.terminal"

local function has(items, value)
  for _, item in ipairs(items) do
    if item == value then return true end
  end
  return false
end

local function copy(source)
  local result = {}
  for key, value in pairs(source) do result[key] = value end
  return result
end

local function observer_args(profile)
  return {
    profile = profile or "pod",
    kind = profile == "node" and "node" or "pod",
    name = profile == "node" and "worker-1" or "web-0",
    context = "staging",
    namespace = "payments",
    kubectl = "/usr/bin/kubectl",
    cwd = "/work/app",
  }
end

local function fixture()
  local state = {
    session_id = "session-1",
    windows = {},
    blocks = {},
    process = {},
    actions = {},
    bindings = {},
    splits = {},
    relabels = {},
    focuses = {},
    calls = {},
    local_host_id = "local-host",
  }

  function state:call_count(name)
    return self.calls[name] or 0
  end

  function state:add_window(window_id, block_id, host_id)
    local block = {
      block_id = block_id,
      creator_name = TERMINAL,
      flavor = TERMINAL .. ".shell",
      host_id = host_id or self.local_host_id,
    }
    self.windows[#self.windows + 1] = {
      window_id = window_id,
      focused_block_id = block_id,
      layers = { { kind = "tiled", blocks = { block } } },
    }
    self.blocks[#self.blocks + 1] = {
      block_id = block_id, label = "source", placement = "placed", window_id = window_id,
    }
    self.process[block_id] = { child = { pid = 100 } }
    return block
  end

  function state:block(block_id)
    for _, block in ipairs(self.blocks) do
      if block.block_id == block_id then return block end
    end
  end

  local function view(args)
    state.calls["session.view"] = state:call_count("session.view") + 1
    if args.session_id and args.session_id ~= state.session_id then
      return nil, "unknown session"
    end
    return {
      session_id = state.session_id,
      active_window_id = state.windows[1] and state.windows[1].window_id,
      windows = state.windows,
    }
  end

  rex = {
    action = function(spec)
      assert(type(spec) == "table" and type(spec.name) == "string")
      state.actions[spec.name] = spec
    end,
    bind = function(key, action)
      state.bindings[#state.bindings + 1] = { key = key, action = action }
    end,
    call = function(name, args)
      state.calls[name] = state:call_count(name) + 1
      assert(name == "server.status", "unexpected rex.call: " .. tostring(name))
      assert(type(args) == "table")
      return { host_id = state.local_host_id }
    end,
    layout = {
      block = function(spec)
        state.calls["layout.block"] = state:call_count("layout.block") + 1
        return spec
      end,
    },
    session = {
      view = view,
      list_blocks = function(args)
        state.calls["session.list_blocks"] = state:call_count("session.list_blocks") + 1
        assert(args.session_id == state.session_id)
        return { blocks = state.blocks }
      end,
      new_split = function(spec)
        state.calls["session.new_split"] = state:call_count("session.new_split") + 1
        assert(spec.session_id == state.session_id)
        local anchor = assert(state:block(spec.anchor_id), "unknown split anchor")
        local block_id = "panel-" .. tostring(#state.splits + 1)
        local panel = {
          block_id = block_id,
          label = spec.layout and spec.layout.label,
          placement = "placed",
          window_id = anchor.window_id,
        }
        state.blocks[#state.blocks + 1] = panel
        state.process[block_id] = { child = { pid = 100 + #state.splits + 1 } }
        state.splits[#state.splits + 1] = { spec = spec, block = panel }
        return { block_ids = { block_id } }
      end,
      set_block_label = function(spec)
        state.calls["session.set_block_label"] = state:call_count("session.set_block_label") + 1
        local block = assert(state:block(spec.block_id), "unknown block to relabel")
        state.relabels[#state.relabels + 1] = {
          block_id = spec.block_id, old_label = block.label, new_label = spec.label,
        }
        block.label = spec.label
        return true
      end,
      focus = function(spec)
        state.calls["session.focus"] = state:call_count("session.focus") + 1
        state.focuses[#state.focuses + 1] = spec
        return true
      end,
      focus_block = function(spec)
        state.calls["session.focus_block"] = state:call_count("session.focus_block") + 1
        state.focuses[#state.focuses + 1] = spec
        return true
      end,
    },
    block = {
      call = function(flavor, method, args)
        assert(flavor == TERMINAL and method == "process")
        state.calls["block.process"] = state:call_count("block.process") + 1
        assert(args.session_id == state.session_id)
        return state.process[args.block_id]
      end,
    },
  }

  function state:setup()
    package.loaded.rexkube = nil
    local plugin = require("rexkube")
    assert(type(plugin.setup) == "function")
    assert(next(self.actions) == nil, "require must not register actions")
    plugin.setup({})
    assert(self.actions.rexkube_observe, "observe action was not registered")
    assert(self.actions.rexkube_node_shell, "node shell action was not registered")
    return plugin
  end

  function state:run(name, args, block_id, extra_ctx)
    local ctx = { session_id = self.session_id, block_id = block_id or "source-1" }
    if extra_ctx then
      for key, value in pairs(extra_ctx) do ctx[key] = value end
    end
    local action = assert(self.actions[name], "missing action " .. name)
    return action.run(ctx, args)
  end

  state:add_window("window-1", "source-1")
  return state
end

local function check(name, test)
  local ok, err = pcall(test)
  if not ok then
    io.stderr:write("FAIL ", name, ": ", tostring(err), "\n")
    os.exit(1)
  end
  print("ok - " .. name)
end

local function argv_of(split)
  local spec = split.spec
  assert(spec.layout and spec.layout.options)
  local options = spec.layout.options
  assert(options.shell == "none")
  assert(options.cwd == "/work/app")
  assert(options.exit and options.exit.on_completion == false)
  local argv = options.command
  assert(type(argv) == "table" and argv[1] == "/usr/bin/env")
  assert(argv[2] == "REXKUBE_AUTOPANEL=1")
  assert(has(argv, "/usr/bin/kubectl"))
  assert(not has(argv, "sh") and not has(argv, "-c"), "panels must use argv, not a shell")
  return argv
end

check("setup registers actions without reading or changing Rex state", function()
  local state = fixture()
  state:setup()
  assert(state:call_count("session.view") == 0)
  assert(state:call_count("session.list_blocks") == 0)
  assert(state:call_count("server.status") == 0)
  assert(#state.splits == 0 and #state.relabels == 0 and #state.focuses == 0)
end)

check("malicious metadata is rejected before any panel change", function()
  local state = fixture()
  state:setup()
  for _, field in ipairs({ "name", "namespace" }) do
    local args = observer_args("pod")
    args[field] = "bad; rm -rf /"
    local ok = pcall(function() state:run("rexkube_observe", args) end)
    assert(not ok, "unsafe " .. field .. " should be rejected")
  end
  local args = observer_args("pod")
  args.name = "web-0\nmalicious"
  assert(not pcall(function() state:run("rexkube_observe", args) end))
  args = observer_args("pod")
  args.context = "-dangerous-context"
  assert(not pcall(function() state:run("rexkube_observe", args) end))
  args = observer_args("pod")
  args.aws_config_file = "relative/config"
  assert(not pcall(function() state:run("rexkube_observe", args) end))
  assert(#state.splits == 0 and #state.relabels == 0 and #state.focuses == 0)
end)

check("context containing spaces remains one kubectl argv item", function()
  local state = fixture()
  state:setup()
  local args = observer_args("pod_status")
  args.context = "production eu west"
  state:run("rexkube_observe", args)
  assert(#state.splits == 1)
  local argv = argv_of(state.splits[1])
  local found = false
  for index, item in ipairs(argv) do
    if item == "--context" then
      assert(argv[index + 1] == "production eu west")
      found = true
    end
  end
  assert(found, "kubectl must receive a context argument")
end)

check("pod profile opens status and logs observers with safe argv", function()
  local state = fixture()
  state:setup()
  local args = observer_args("pod")
  args.kubeconfig = "/tmp/kube config"
  args.aws_profile = "oncall"
  args.container = "api"
  local result = state:run("rexkube_observe", args)
  assert(type(result) == "table" and result.profile == "pod")
  assert(#result.panels == 2 and #state.splits == 2)
  assert(state.splits[1].spec.direction == "horizontal")
  assert(state.splits[2].spec.direction == "vertical")
  for _, split in ipairs(state.splits) do
    assert(split.spec.focus == false)
    assert(split.spec.side == "after")
    assert(split.spec.layout.flavor == TERMINAL .. ".shell")
    assert(split.spec.layout.label == split.block.label)
    argv_of(split)
  end
  local status = argv_of(state.splits[1])
  local logs = argv_of(state.splits[2])
  assert(status[3] == "KUBECONFIG=/tmp/kube config")
  assert(status[4] == "AWS_PROFILE=oncall" and status[5] == "/usr/bin/kubectl")
  assert(has(status, "get") and has(status, "pod") and has(status, "web-0"))
  assert(has(status, "--watch") or has(status, "-w"))
  assert(has(logs, "logs") and has(logs, "pod/web-0"))
  assert(has(logs, "--follow") or has(logs, "-f"))
  assert(has(logs, "--container") and has(logs, "api"))
  assert(#state.focuses == 0, "observers must leave focus in the source terminal")
end)

check("node profile opens status and pods-on-node observers", function()
  local state = fixture()
  state:setup()
  local result = state:run("rexkube_observe", observer_args("node"))
  assert(type(result) == "table" and result.profile == "node")
  assert(#result.panels == 2 and #state.splits == 2)
  local status = argv_of(state.splits[1])
  local pods = argv_of(state.splits[2])
  assert(has(status, "get") and has(status, "node") and has(status, "worker-1"))
  assert(has(pods, "get") and has(pods, "pods"))
  assert(has(pods, "--field-selector=spec.nodeName=worker-1"))
  assert(#state.focuses == 0)
  for _, split in ipairs(state.splits) do assert(split.spec.focus == false) end
  for _, split in ipairs(state.splits) do
    assert(not has(argv_of(split), "debug"), "node observation must not open a shell")
  end
end)

check("same window and resource reuses live role panels", function()
  local state = fixture()
  state:setup()
  state:run("rexkube_observe", observer_args("pod"))
  local second = state:run("rexkube_observe", observer_args("pod"))
  assert(#state.splits == 2, "repeat observation must not duplicate panels")
  assert(#second.panels == 2)
  for _, panel in ipairs(second.panels) do
    assert(panel.reused == true and panel.created == false)
  end

  state:add_window("window-2", "source-2")
  state:run("rexkube_observe", observer_args("pod"), "source-2")
  assert(#state.splits == 4, "panel reuse must be scoped to the source window")
  assert(state.splits[3].block.window_id == "window-2")
  assert(state.splits[4].block.window_id == "window-2")
end)

check("auth environment stays in argv and changes panel identity", function()
  local state = fixture()
  state:setup()
  local args = observer_args("pod_status")
  args.path = "/opt/custom bin:/usr/bin"
  args.home = "/home/on call"
  args.aws_config_file = "/home/on call/.aws/config"
  args.aws_shared_credentials_file = "/home/on call/.aws/credentials"
  args.google_application_credentials = "/home/on call/gcp/key.json"
  args.azure_config_dir = "/home/on call/.azure"
  args.aws_region = "eu-west-1"
  args.aws_profile = "oncall"
  state:run("rexkube_observe", args)
  assert(#state.splits == 1)
  local argv = argv_of(state.splits[1])
  for _, assignment in ipairs({
    "PATH=/opt/custom bin:/usr/bin",
    "HOME=/home/on call",
    "AWS_CONFIG_FILE=/home/on call/.aws/config",
    "AWS_SHARED_CREDENTIALS_FILE=/home/on call/.aws/credentials",
    "GOOGLE_APPLICATION_CREDENTIALS=/home/on call/gcp/key.json",
    "AZURE_CONFIG_DIR=/home/on call/.azure",
    "AWS_REGION=eu-west-1",
    "AWS_PROFILE=oncall",
  }) do
    assert(has(argv, assignment), "missing single argv assignment: " .. assignment)
  end

  local repeat_result = state:run("rexkube_observe", copy(args))
  assert(#state.splits == 1 and repeat_result.panels[1].reused == true)

  local changed_path = copy(args)
  changed_path.path = "/opt/other bin:/usr/bin"
  state:run("rexkube_observe", changed_path)
  assert(#state.splits == 2)
  assert(state.splits[2].block.label ~= state.splits[1].block.label)

  local changed_config = copy(args)
  changed_config.aws_config_file = "/home/on call/.aws/other config"
  state:run("rexkube_observe", changed_config)
  assert(#state.splits == 3)
  assert(state.splits[3].block.label ~= state.splits[1].block.label)
  assert(state.splits[3].block.label ~= state.splits[2].block.label)
end)

check("stale panel is relabeled and replaced", function()
  local state = fixture()
  state:setup()
  state:run("rexkube_observe", observer_args("pod_status"))
  assert(#state.splits == 1)
  local old = state.splits[1].block
  local old_label = old.label
  state.process[old.block_id] = { last_exit = { exit_code = 0 } }
  local result = state:run("rexkube_observe", observer_args("pod_status"))
  assert(#state.relabels == 1 and state.relabels[1].block_id == old.block_id)
  assert(state.relabels[1].new_label ~= old_label)
  assert(#state.splits == 2 and state.splits[2].block.label == old_label)
  assert(#result.panels == 1 and result.panels[1].created == true)
  assert(#state.focuses == 0)
end)

check("node shell is an explicit, focused action", function()
  local state = fixture()
  state:setup()
  local node = observer_args("node")
  state:run("rexkube_observe", node)
  for _, split in ipairs(state.splits) do
    assert(not has(argv_of(split), "debug"))
  end
  local before = #state.splits
  local shell_args = observer_args("node")
  shell_args.profile = nil
  state:run("rexkube_node_shell", shell_args)
  local debug_panel
  for i = before + 1, #state.splits do
    local argv = argv_of(state.splits[i])
    if has(argv, "debug") then
      debug_panel = state.splits[i]
      assert(has(argv, "node/worker-1"))
      assert(has(argv, "-it"))
      assert(has(argv, "/bin/sh"))
      assert(debug_panel.spec.focus == true)
    end
  end
  assert(debug_panel, "explicit node-shell action must create the debug panel")
end)

check("a remote source host cannot open panels", function()
  local state = fixture()
  state.windows[1].layers[1].blocks[1].host_id = "remote-host"
  state:setup()
  local ok = pcall(function()
    state:run("rexkube_observe", observer_args("pod"))
  end)
  assert(not ok, "remote source should be rejected")
  assert(state:call_count("server.status") > 0)
  assert(#state.splits == 0 and #state.relabels == 0 and #state.focuses == 0)
end)

check("an unverifiable source host cannot open panels", function()
  local state = fixture()
  state.windows[1].layers[1].blocks[1].host_id = nil
  state:setup()
  local ok = pcall(function()
    state:run("rexkube_observe", observer_args("pod"))
  end)
  assert(not ok, "missing source host must fail closed")
  assert(#state.splits == 0 and #state.relabels == 0 and #state.focuses == 0)
end)

print("rexkube Lua plugin: ok")
