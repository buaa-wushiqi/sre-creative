-- Run with: lua rexledger/tests/test_plugin.lua [absolute/path/to/rexledger]
local plugin_root = arg[1] or "rexledger"
local lua_dir = plugin_root .. "/rex/lua"
package.path = lua_dir .. "/?.lua;" .. lua_dir .. "/?/init.lua;" .. package.path

local actions = {}
local bindings = {}
local opened
local pwd = "file:///tmp/rex%20project"
local pwd_calls = 0

rex = {
  action = function(spec)
    actions[#actions + 1] = spec
  end,
  bind = function(key, action)
    bindings[#bindings + 1] = { key = key, action = action }
  end,
  block = {
    call = function(flavor, method, args)
      assert(flavor == "com.superlogical.terminal")
      assert(method == "pwd")
      assert(args.block_id == "block-1")
      assert(args.session_id == "session-1")
      pwd_calls = pwd_calls + 1
      return { pwd = pwd }
    end,
  },
  layout = {
    block = function(spec)
      return spec
    end,
  },
  session = {
    new_window = function(spec)
      opened = spec
      return spec
    end,
  },
}

local plugin = require("rexledger")
assert(type(plugin.setup) == "function")
assert(#actions == 0, "require must not register actions")

plugin.setup({}, { module_dir = plugin_root })
assert(#actions == 3)
assert(#bindings == 1)
assert(bindings[1].key == "ctrl+shift+g")
assert(bindings[1].action == "rexledger_open_hub")
assert(actions[1].name == "rexledger_open_hub")
assert(actions[2].name == "rexledger_open_failures")
assert(actions[3].name == "rexledger_open_slow")

local context = { block_id = "block-1", session_id = "session-1" }
assert(actions[2].run(context) == opened)
assert(opened.layout.flavor == "com.superlogical.terminal.shell")
assert(opened.layout.options.shell == "none")
assert(opened.layout.options.cwd == "/tmp/rex project")
local command = opened.layout.options.command
assert(command[1] == plugin_root .. "/bin/rexledger")
assert(command[2] == "hub")
assert(command[3] == "--kind" and command[4] == "failed")
assert(command[5] == "--cwd" and command[6] == "/tmp/rex project")
assert(pwd_calls == 1)

-- Reloading registers the current config again, without executing an action.
plugin.setup({
  key = false,
  bin = "/custom/rexledger",
  db = "/tmp/rexledger-custom.sqlite3",
}, nil)
assert(#actions == 6)
assert(#bindings == 1)
assert(pwd_calls == 1)
assert(actions[6].run({}) == opened)
command = opened.layout.options.command
assert(command[1] == "/custom/rexledger")
assert(command[2] == "hub")
assert(command[3] == "--kind" and command[4] == "slow")
assert(command[5] == "--db" and command[6] == "/tmp/rexledger-custom.sqlite3")
assert(command[7] == nil)

pwd = "file://other-host/tmp/unsafe"
actions[4].run(context)
assert(opened.layout.options.cwd == nil)
assert(opened.layout.options.command[3] == "--db")
assert(opened.layout.options.command[4] == "/tmp/rexledger-custom.sqlite3")
assert(opened.layout.options.command[5] == nil)

local ok = pcall(plugin.setup, { db = "relative.sqlite3" }, nil)
assert(not ok, "opts.db should be an absolute path")

print("rexledger Lua plugin: ok")
