-- Rex Ledger's Amber entry point. Keep setup declarative: it is called on
-- config checks and reloads as well as normal startup.
local M = {}

local TERMINAL = "com.superlogical.terminal"

local function launcher(opts, plugin_ctx)
  if type(opts.bin) == "string" and opts.bin ~= "" then
    return opts.bin
  end
  if plugin_ctx and type(plugin_ctx.module_dir) == "string"
      and plugin_ctx.module_dir ~= "" then
    return plugin_ctx.module_dir .. "/bin/rexledger"
  end
  -- Direct require() without Amber can use a PATH-installed command.
  return "rexledger"
end

local function decode_file_uri(value)
  if value:sub(1, 7) ~= "file://" then
    return value
  end
  local host, path = value:match("^file://([^/]*)(/.*)$")
  if not path or (host ~= "" and host ~= "localhost") then
    return nil
  end
  return (path:gsub("%%(%x%x)", function(byte)
    return string.char(tonumber(byte, 16))
  end))
end

local function pane_cwd(action_ctx)
  if not action_ctx or not action_ctx.block_id
      or not rex.block or type(rex.block.call) ~= "function" then
    return nil
  end

  local ok, location = pcall(rex.block.call, TERMINAL, "pwd", {
    block_id = action_ctx.block_id,
    session_id = action_ctx.session_id,
  })
  if not ok or type(location) ~= "table" or type(location.pwd) ~= "string" then
    return nil
  end
  local cwd = decode_file_uri(location.pwd)
  if cwd and cwd:sub(1, 1) == "/" and not cwd:find("\0", 1, true) then
    return cwd
  end
  return nil
end

local function open_hub(bin, kind, db, action_ctx)
  local command = { bin, "hub" }
  if kind then
    command[#command + 1] = "--kind"
    command[#command + 1] = kind
  end
  if db then
    command[#command + 1] = "--db"
    command[#command + 1] = db
  end

  local options = { shell = "none", command = command }
  local cwd = pane_cwd(action_ctx)
  if cwd then
    options.cwd = cwd
    command[#command + 1] = "--cwd"
    command[#command + 1] = cwd
  end

  return rex.session.new_window({
    layout = rex.layout.block({
      flavor = TERMINAL .. ".shell",
      options = options,
    }),
  })
end

local function register_action(name, title, description, bin, kind, db)
  rex.action({
    name = name,
    title = title,
    description = description,
    category = "Rex Ledger",
    run = function(action_ctx)
      return open_hub(bin, kind, db, action_ctx)
    end,
  })
end

---@param opts table
---@param ctx? AmberPluginContext
function M.setup(opts, ctx)
  opts = opts or {}
  local bin = launcher(opts, ctx)
  local db = opts.db
  if db ~= nil and (type(db) ~= "string" or db:sub(1, 1) ~= "/") then
    error("rexledger: opts.db must be an absolute path")
  end

  register_action(
    "rexledger_open_hub",
    "Rex Ledger: Open command hub",
    "Find and reuse commands captured in Rex terminals.",
    bin,
    nil,
    db
  )
  register_action(
    "rexledger_open_failures",
    "Rex Ledger: Failed commands",
    "Open the command hub filtered to failed commands.",
    bin,
    "failed",
    db
  )
  register_action(
    "rexledger_open_slow",
    "Rex Ledger: Slow commands",
    "Open the command hub filtered to slow commands.",
    bin,
    "slow",
    db
  )

  local key = opts.key
  if key == nil then
    key = "ctrl+shift+g"
  end
  if key and key ~= "" then
    rex.bind(key, "rexledger_open_hub")
  end
end

return M
