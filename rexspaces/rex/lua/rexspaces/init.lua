-- Rex Project Spaces: file whole Rex windows by the project of every terminal
-- block in them. Setup only registers actions; all inspection happens on run.
local M = { _internal = {} }

local TERMINAL = "com.superlogical.terminal"
local LABEL_PREFIX = "Rex Space: "

local function fail(message)
  error("rexspaces: " .. tostring(message), 0)
end

local function call(method, args)
  local result, err = rex.call(method, args)
  if result == nil then fail(method .. ": " .. tostring(err or "no result")) end
  return result
end

-- Rex terminal pwd returns a file URL; plain absolute paths are accepted too.
local function normalize_path(value)
  if type(value) ~= "string" or value == "" then return nil end
  local path = value
  if path:sub(1, 7) == "file://" then
    local host
    host, path = path:match("^file://([^/]*)(/.*)$")
    if not path or (host ~= "" and host ~= "localhost") then return nil end
    path = path:gsub("%%(%x%x)", function(hex)
      return string.char(tonumber(hex, 16))
    end)
  end
  if path:sub(1, 1) ~= "/" or path:find("[%c]") then return nil end
  path = path:gsub("/+$", "")
  return path ~= "" and path or "/"
end
M._internal.normalize_path = normalize_path

-- Two exactly-representable 32-bit rolling hashes keep same-basename projects
-- distinct without a state file. A label stays well under Rex's 128-byte cap.
local function project_label(root)
  local h1, h2 = 5381, 2166136261
  for i = 1, #root do
    local byte = root:byte(i)
    h1 = (h1 * 33 + byte) % 4294967296
    h2 = (h2 * 65599 + byte) % 4294967296
  end
  local base = root:match("([^/]+)$") or "root"
  base = base:gsub("[%c]", "?")
  if #base > 80 then
    -- Keep the display part short; the hash still covers the full root.
    base = base:sub(1, 80)
    while #base > 0 and base:byte(#base) >= 128 do
      base = base:sub(1, -2)
    end
    if base == "" then base = "project" end
  end
  return LABEL_PREFIX .. base .. " [" .. string.format("%08x%08x", h1, h2) .. "]"
end
M._internal.project_label = project_label

local function is_terminal(block)
  if block.creator_name == TERMINAL then return true end
  if type(block.flavor) == "string"
      and block.flavor:sub(1, #TERMINAL) == TERMINAL then return true end
  -- Older/incomplete views may omit both identifiers; ask the terminal for
  -- pwd instead of silently declaring the window to have no terminals.
  return block.creator_name == nil and block.flavor == nil
end

local function window_block_ids(window)
  local ids, seen = {}, {}
  for _, layer in ipairs(window.layers or {}) do
    for _, block in ipairs(layer.blocks or {}) do
      local id = block.block_id
      if id and not seen[id] and is_terminal(block) then
        ids[#ids + 1], seen[id] = id, true
      end
    end
  end
  return ids
end
M._internal.window_block_ids = window_block_ids

local function find_window(view, id)
  for _, window in ipairs(view.windows or {}) do
    if window.window_id == id then return window end
  end
end

local function current_window(view, ctx)
  if ctx.block_id then
    for _, window in ipairs(view.windows or {}) do
      for _, layer in ipairs(window.layers or {}) do
        for _, block in ipairs(layer.blocks or {}) do
          if block.block_id == ctx.block_id then return window end
        end
      end
    end
    return nil
  end
  return find_window(view, ctx.window_id or view.active_window_id)
end
M._internal.current_window = current_window

local function has_interactive_client(ctx)
  return type(ctx.client_id) == "string" and ctx.client_id ~= ""
    and ctx.origin ~= "api" and ctx.origin ~= "script"
end
M._internal.has_interactive_client = has_interactive_client

local function try_view(session_id)
  local viewed, result, err = pcall(rex.session.view, { session_id = session_id })
  if viewed and result then return result end
  local attached_ok, attached, attach_err = pcall(rex.session.attach, {
    session_id = session_id,
  })
  if attached_ok and attached and attached.view then return attached.view end
  return nil, (attached_ok and attach_err) or (not attached_ok and attached)
    or (viewed and err) or (not viewed and result) or "session is not visible"
end

local function view(session_id)
  local result, err = try_view(session_id)
  if not result then fail("cannot view session " .. session_id .. ": " .. tostring(err)) end
  return result
end

local function ensure_attached(session_id)
  local attached, err = rex.session.attach({ session_id = session_id })
  if not attached then fail("cannot attach to project session " .. session_id .. ": " .. tostring(err)) end
  return attached
end

local function git_root(cwd, cache)
  if cache[cwd] then return cache[cwd] end
  local ok, result = pcall(rex.exec,
    { "git", "-C", cwd, "rev-parse", "--show-toplevel" }, { timeout = 3 })
  local root
  if ok and result and result.ok and type(result.stdout) == "string" then
    root = normalize_path(result.stdout:gsub("[\r\n]+$", ""))
  end
  root = root or cwd
  cache[cwd] = root
  return root
end

local function block_host_id(window, block_id)
  for _, layer in ipairs(window.layers or {}) do
    for _, block in ipairs(layer.blocks or {}) do
      if block.block_id == block_id then return block.host_id end
    end
  end
end

local function local_host_id(cache)
  if not cache._host_checked then
    cache._host_checked = true
    local ok, status = pcall(rex.call, "server.status", {})
    cache._host_id = ok and status and status.host_id or nil
  end
  return cache._host_id
end

local function window_root(session_id, window, cache)
  local ids = window_block_ids(window)
  if #ids == 0 then return nil, "no terminal blocks" end
  local root
  for _, block_id in ipairs(ids) do
    local host_id = block_host_id(window, block_id)
    if host_id then
      local server_host = local_host_id(cache)
      if not server_host or server_host ~= host_id then
        return nil, "terminal block " .. block_id .. " is on another or unverifiable host"
      end
    end
    local ok, result = pcall(rex.block.call, TERMINAL, "pwd", {
      session_id = session_id, block_id = block_id,
    })
    local cwd = ok and type(result) == "table" and normalize_path(result.pwd) or nil
    if not cwd then return nil, "unreadable terminal directory in block " .. block_id end
    local here = git_root(cwd, cache)
    if root and root ~= here then
      return nil, "mixed project roots (" .. root .. " and " .. here .. ")"
    end
    root = here
  end
  return root
end

local function session_list()
  return call("session.list", {}).sessions or {}
end

local function project_session(sessions, label)
  local found
  for _, session in ipairs(sessions) do
    if session.label == label then
      if found then fail("more than one session is named " .. label) end
      found = session.session_id
    end
  end
  return found
end

local function destination(label)
  local session_id = project_session(session_list(), label)
  local created = false
  if not session_id then
    local result = call("session.create", { label = label })
    session_id, created = result.session_id, true
    if not session_id then fail("session.create returned no session_id") end
  end
  ensure_attached(session_id)
  return session_id, created
end

local function select_for_client(ctx, session_id, window_id)
  if not has_interactive_client(ctx) then return false end
  if not (rex.client and type(rex.client.queue) == "function") then
    fail("window moved, but rex.client.queue is unavailable")
  end
  local ok, result, err = pcall(rex.client.queue, "session.select", {
    session_id = session_id, window_id = window_id,
  })
  if not ok or err ~= nil then
    fail("window moved, but session.select failed: " .. tostring(ok and err or result))
  end
  return true
end

local function transfer(source_id, window_id, target_id)
  return call("session.transfer_window", {
    session_id = source_id,
    window_id = window_id,
    to_session_id = target_id,
    focus = true,
  })
end

function M.file_current(ctx)
  ctx = ctx or {}
  if not ctx.session_id then fail("file_current needs a Rex session") end
  local source = view(ctx.session_id)
  local window = current_window(source, ctx)
  if not window or not window.window_id then fail("cannot find the focused window") end

  local cache = {}
  local root, reason = window_root(ctx.session_id, window, cache)
  if not root then fail("cannot file window " .. window.window_id .. ": " .. reason) end
  local label = project_label(root)
  local target_id = project_session(session_list(), label)
  if target_id == ctx.session_id then
    return { root = root, label = label, session_id = target_id,
      window_id = window.window_id, moved = false, created = false }
  end

  -- Inspect again just before the move: a pane may have changed directory
  -- while git or session calls were running.
  local latest = find_window(view(ctx.session_id), window.window_id)
  local fresh, fresh_reason = latest and window_root(ctx.session_id, latest, {})
  if fresh ~= root then
    fail("window changed before filing: " .. tostring(fresh_reason or fresh or "missing"))
  end

  local created = false
  if not target_id then target_id, created = destination(label)
  else ensure_attached(target_id) end
  if target_id == ctx.session_id then
    return { root = root, label = label, session_id = target_id,
      window_id = window.window_id, moved = false, created = false }
  end
  ensure_attached(ctx.session_id)
  transfer(ctx.session_id, window.window_id, target_id)
  local selected = select_for_client(ctx, target_id, window.window_id)
  return { root = root, label = label, session_id = target_id,
    window_id = window.window_id, moved = true, created = created, selected = selected }
end

local function candidates_for(root, label, cache)
  local sessions = session_list()
  local target_id = project_session(sessions, label)
  local windows, excluded = {}, {}
  for _, session in ipairs(sessions) do
    local source, err = try_view(session.session_id)
    if not source then
      excluded[#excluded + 1] = { session_id = session.session_id,
        reason = "cannot view session: " .. tostring(err) }
    else
      for _, window in ipairs(source.windows or {}) do
        if session.session_id ~= target_id and window.window_id then
          local found, reason = window_root(session.session_id, window, cache)
          if found == root then
            windows[#windows + 1] = { session_id = session.session_id,
              source_label = session.label,
              window_id = window.window_id, label = window.label or "" }
          elseif not found then
            excluded[#excluded + 1] = { session_id = session.session_id,
              window_id = window.window_id, reason = reason }
          end
        end
      end
    end
  end
  return target_id, windows, excluded
end

local function confirm_gather(ctx, root, windows)
  if not (has_interactive_client(ctx) and rex.ui
      and type(rex.ui.pick) == "function") then
    return false
  end
  local names = {}
  for i = 1, math.min(#windows, 5) do
    local item = windows[i]
    local title = item.label ~= "" and item.label or item.window_id
    names[#names + 1] = title .. " (" .. (item.source_label or item.session_id) .. ")"
  end
  if #windows > 5 then names[#names + 1] = "+" .. (#windows - 5) .. " more" end
  local choice, err = rex.ui.pick({
    title = "Gather project windows",
    placeholder = root,
    confirm = "Move windows",
    items = {
      { id = "move", title = "Move " .. #windows .. " window(s)",
        subtitle = root, detail = table.concat(names, " · "), icon = "folder" },
      { id = "cancel", title = "Cancel", icon = "gear" },
    },
  })
  if err and err ~= "cancelled" then fail("confirmation failed: " .. tostring(err)) end
  return choice == "move"
end

function M.gather_project(ctx, args)
  ctx, args = ctx or {}, args or {}
  if not ctx.session_id then fail("gather_project needs a Rex session") end
  local source = view(ctx.session_id)
  local window = current_window(source, ctx)
  if not window or not window.window_id then fail("cannot find the focused window") end

  local cache = {}
  local root, reason = window_root(ctx.session_id, window, cache)
  if not root then fail("cannot gather from window " .. window.window_id .. ": " .. reason) end
  local label = project_label(root)
  local target_id, windows, excluded = candidates_for(root, label, cache)
  local result = { root = root, label = label, session_id = target_id,
    count = #windows, windows = windows, excluded = excluded,
    moved = 0, skipped = 0, confirmed = false, created = false }
  if #windows == 0 then return result end

  local confirmed = args.confirm == true or confirm_gather(ctx, root, windows)
  if not confirmed then return result end
  result.confirmed = true

  local last_window
  local fresh_cache, attached_sources = {}, {}
  local target_attached = false
  for _, candidate in ipairs(windows) do
    local latest, err = try_view(candidate.session_id)
    local current = latest and find_window(latest, candidate.window_id)
    local fresh, fresh_reason = current and window_root(candidate.session_id, current, fresh_cache)
    if fresh ~= root then
      result.skipped = result.skipped + 1
      result.excluded[#result.excluded + 1] = { session_id = candidate.session_id,
        window_id = candidate.window_id,
        reason = err or fresh_reason or "window changed before transfer" }
    else
      if not target_id then
        target_id, result.created = destination(label)
        result.session_id = target_id
        target_attached = true
      end
      -- An existing destination might not be attached to this connection.
      if not target_attached then
        ensure_attached(target_id)
        target_attached = true
      end
      if candidate.session_id ~= target_id then
        if not attached_sources[candidate.session_id] then
          ensure_attached(candidate.session_id)
          attached_sources[candidate.session_id] = true
        end
        local transferred, transfer_err = rex.call("session.transfer_window", {
          session_id = candidate.session_id,
          window_id = candidate.window_id,
          to_session_id = target_id,
          focus = true,
        })
        if not transferred then
          fail("transferred " .. result.moved .. " of " .. #windows
            .. " windows; session.transfer_window: " .. tostring(transfer_err))
        end
        result.moved = result.moved + 1
        last_window = candidate.window_id
      end
    end
  end
  if last_window then result.selected = select_for_client(ctx, target_id, last_window) end
  return result
end

---@param opts? table
---@param ctx? AmberPluginContext
function M.setup(opts, ctx)
  opts = opts or {}
  rex.action({
    name = "rexspaces_file_current",
    title = "Project Spaces: File Current Window",
    description = "Move this whole Rex window to its project session.",
    category = "Project Spaces",
    run = function(action_ctx) return M.file_current(action_ctx) end,
  })
  rex.action({
    name = "rexspaces_gather_project",
    title = "Project Spaces: Gather Project Windows",
    description = "Preview and gather all same-project windows across sessions.",
    category = "Project Spaces",
    args = { confirm = "boolean?" },
    run = function(action_ctx, args) return M.gather_project(action_ctx, args) end,
  })
  if opts.key and opts.key ~= "" then
    rex.bind(opts.key, "rexspaces_file_current")
  end
end

return M
