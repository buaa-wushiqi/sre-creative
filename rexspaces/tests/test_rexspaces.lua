-- Run from the repository root: lua5.1 rexspaces/tests/test_rexspaces.lua
-- The Rex API is stubbed so the actions can be tested without a Rex server.
local plugin_root = arg[1] or "rexspaces"
local lua_dir = plugin_root .. "/rex/lua"
package.path = lua_dir .. "/?.lua;" .. lua_dir .. "/?/init.lua;" .. package.path

local TERMINAL = "com.superlogical.terminal"

local function window(id, block_ids, label)
  local blocks = {}
  for _, block_id in ipairs(block_ids) do
    blocks[#blocks + 1] = {
      block_id = block_id,
      creator_name = TERMINAL,
      flavor = TERMINAL .. ".shell",
    }
  end
  return {
    window_id = id,
    label = label or id,
    focused_block_id = block_ids[1],
    layers = { { kind = "tiled", blocks = blocks } },
  }
end

local function fixture()
  local state = {
    sessions = {},
    session_order = {},
    actions = {},
    bindings = {},
    pwds = {},
    git_roots = {},
    calls = {},
    transfers = {},
    queued = {},
    created = {},
    picks = {},
    pick_choice = "move",
  }

  function state:add_session(id, label, windows)
    local session = {
      session_id = id,
      label = label,
      windows = windows or {},
    }
    self.sessions[id] = session
    self.session_order[#self.session_order + 1] = id
    return session
  end

  function state:window(id)
    for _, session_id in ipairs(self.session_order) do
      local session = self.sessions[session_id]
      for _, item in ipairs(session.windows) do
        if item.window_id == id then
          return item, session
        end
      end
    end
    return nil, nil
  end

  function state:move(window_id, from_id, to_id)
    local source = self.sessions[from_id]
    local target = self.sessions[to_id]
    assert(source and target, "source and target sessions must exist")
    for index, item in ipairs(source.windows) do
      if item.window_id == window_id then
        table.remove(source.windows, index)
        target.windows[#target.windows + 1] = item
        return item
      end
    end
    return nil
  end

  function state:call_count(name)
    return self.calls[name] or 0
  end

  local function view(args)
    state.calls["session.view"] = state:call_count("session.view") + 1
    local session = state.sessions[args.session_id]
    if not session then
      return nil, "unknown session"
    end
    return {
      session_id = session.session_id,
      label = session.label,
      active_window_id = session.windows[1] and session.windows[1].window_id,
      windows = session.windows,
    }
  end

  local function call(name, args)
    args = args or {}
    state.calls[name] = (state.calls[name] or 0) + 1
    if name == "session.list" then
      local sessions = {}
      for _, id in ipairs(state.session_order) do
        local session = state.sessions[id]
        sessions[#sessions + 1] = { session_id = id, label = session.label }
      end
      return { sessions = sessions }
    elseif name == "session.view" then
      return view(args)
    elseif name == "session.create" then
      local id = "created-" .. tostring(#state.created + 1)
      state:add_session(id, args.label, {})
      state.created[#state.created + 1] = { session_id = id, label = args.label }
      return { session_id = id }
    elseif name == "session.transfer_window" then
      local moved = state:move(args.window_id, args.session_id, args.to_session_id)
      if not moved then
        return nil, "window no longer belongs to source session"
      end
      state.transfers[#state.transfers + 1] = {
        session_id = args.session_id,
        window_id = args.window_id,
        to_session_id = args.to_session_id,
        focus = args.focus,
        object = moved,
      }
      return { revision = #state.transfers, to_revision = #state.transfers }
    elseif name == "server.status" then
      return { host_id = state.server_host_id or "local-host" }
    end
    error("unexpected rex.call: " .. tostring(name))
  end

  rex = {
    action = function(spec)
      assert(type(spec) == "table" and type(spec.name) == "string")
      state.actions[spec.name] = spec
    end,
    bind = function(key, action)
      state.bindings[#state.bindings + 1] = { key = key, action = action }
    end,
    call = call,
    session = {
      view = view,
      attach = function(args)
        state.calls["session.attach"] = state:call_count("session.attach") + 1
        local current, err = view(args)
        if not current then
          return nil, err
        end
        return { view = current }
      end,
    },
    block = {
      call = function(flavor, method, args)
        assert(flavor == TERMINAL and method == "pwd", "unexpected block call")
        state.calls["block.pwd"] = state:call_count("block.pwd") + 1
        local pwd = state.pwds[args.block_id]
        if pwd == nil then
          return nil, "no cwd for block"
        end
        return { pwd = pwd }
      end,
    },
    exec = function(command, opts)
      assert(command[1] == "git" and command[2] == "-C")
      assert(command[4] == "rev-parse" and command[5] == "--show-toplevel")
      assert(opts and type(opts.timeout) == "number" and opts.timeout > 0)
      state.calls["git"] = state:call_count("git") + 1
      local root = state.git_roots[command[3]]
      if root then
        return { ok = true, stdout = root .. "\n" }
      end
      return { ok = false, stdout = "" }
    end,
    ui = {
      pick = function(spec)
        assert(type(spec) == "table" and type(spec.items) == "table")
        state.picks[#state.picks + 1] = spec
        if state.on_pick then
          state.on_pick()
        end
        return state.pick_choice
      end,
    },
    client = {
      queue = function(name, args)
        state.queued[#state.queued + 1] = { name = name, args = args }
      end,
    },
  }

  function state:setup()
    package.loaded.rexspaces = nil
    local plugin = require("rexspaces")
    assert(type(plugin.setup) == "function")
    assert(next(self.actions) == nil, "require() must have no setup side effects")
    plugin.setup({})
    assert(self.actions.rexspaces_file_current, "file_current action was not registered")
    assert(self.actions.rexspaces_gather_project, "gather_project action was not registered")
    return plugin
  end

  function state:run(name, ctx, args)
    local action = assert(self.actions[name], "missing action: " .. name)
    return action.run(ctx, args or {})
  end

  return state
end

local function check(name, fn)
  local ok, err = pcall(fn)
  if not ok then
    io.stderr:write("FAIL ", name, ": ", tostring(err), "\n")
    os.exit(1)
  end
  print("ok - " .. name)
end

check("setup is declarative and side effect free", function()
  local state = fixture()
  state:setup()
  assert(state:call_count("session.list") == 0)
  assert(state:call_count("session.view") == 0)
  assert(state:call_count("session.attach") == 0)
  assert(state:call_count("block.pwd") == 0)
  assert(state:call_count("git") == 0)
  assert(#state.created == 0 and #state.transfers == 0 and #state.picks == 0)
end)

check("file current moves a live window and preserves its IDs", function()
  local state = fixture()
  local live = window("w-app", { "b-app", "b-log" }, "running server")
  state:add_session("s-misc", "Misc", { live })
  state.pwds["b-app"] = "file:///work/app"
  state.pwds["b-log"] = "file:///work/app/subdir"
  state.git_roots["/work/app"] = "/work/app"
  state.git_roots["/work/app/subdir"] = "/work/app"
  state:setup()

  local result = state:run("rexspaces_file_current", {
    session_id = "s-misc", block_id = "b-app", client_id = "client-1",
  })
  assert(type(result) == "table" and result.root == "/work/app")
  assert(result.window_id == "w-app" and result.session_id == "created-1")
  assert(result.moved and result.moved ~= 0)
  assert(#state.created == 1 and #state.transfers == 1)
  assert(state.transfers[1].session_id == "s-misc")
  assert(state.transfers[1].window_id == "w-app")
  assert(state.transfers[1].to_session_id == "created-1")
  assert(state.transfers[1].object == live, "transfer must retain the live window object")
  assert(state:window("w-app") == live)
  assert(live.layers[1].blocks[1].block_id == "b-app")
  assert(live.layers[1].blocks[2].block_id == "b-log")
  assert(#state.queued == 1 and state.queued[1].name == "session.select")
  assert(state.queued[1].args.session_id == "created-1")
  assert(state.queued[1].args.window_id == "w-app")
end)

check("project labels distinguish equal basenames and reuse sessions", function()
  local state = fixture()
  state:add_session("s-a", "Misc A", { window("w-a", { "b-a" }) })
  state:add_session("s-b", "Misc B", { window("w-b", { "b-b" }) })
  state.pwds["b-a"] = "/teams/alpha/app"
  state.pwds["b-b"] = "/teams/beta/app"
  state.git_roots["/teams/alpha/app"] = "/teams/alpha/app"
  state.git_roots["/teams/beta/app"] = "/teams/beta/app"
  local plugin = state:setup()
  assert(type(plugin._internal.project_label) == "function")
  local first_label = plugin._internal.project_label("/teams/alpha/app")
  local second_label = plugin._internal.project_label("/teams/beta/app")
  assert(first_label ~= second_label, "same basename must not collide")
  assert(first_label:find("app", 1, true) and second_label:find("app", 1, true))

  local first = state:run("rexspaces_file_current", { session_id = "s-a", block_id = "b-a" })
  local second = state:run("rexspaces_file_current", { session_id = "s-b", block_id = "b-b" })
  assert(first.session_id ~= second.session_id)
  assert(#state.created == 2 and #state.transfers == 2)
  assert(state.created[1].label == first_label and state.created[2].label == second_label)

  local again = state:run("rexspaces_file_current", {
    session_id = first.session_id, block_id = "b-a",
  })
  assert(type(again) == "table" and again.session_id == first.session_id)
  assert(#state.created == 2, "second filing must not create a duplicate session")
  assert(#state.transfers == 2, "second filing must not transfer an already filed window")
end)

check("file current reuses a matching existing project session", function()
  local state = fixture()
  state:add_session("s-misc", "Misc", { window("w-app", { "b-app" }) })
  state:add_session("s-existing", "temporary label", {})
  state.pwds["b-app"] = "/work/app"
  state.git_roots["/work/app"] = "/work/app"
  local plugin = state:setup()
  state.sessions["s-existing"].label = plugin._internal.project_label("/work/app")

  local result = state:run("rexspaces_file_current", {
    session_id = "s-misc", block_id = "b-app",
  })
  assert(result.session_id == "s-existing")
  assert(#state.created == 0 and #state.transfers == 1)
  assert(state.transfers[1].to_session_id == "s-existing")
end)

check("file current refuses a window containing mixed projects", function()
  local state = fixture()
  state:add_session("s-misc", "Misc", { window("w-mixed", { "b-one", "b-two" }) })
  state.pwds["b-one"] = "/work/one"
  state.pwds["b-two"] = "/work/two"
  state.git_roots["/work/one"] = "/work/one"
  state.git_roots["/work/two"] = "/work/two"
  state:setup()
  local ok, result = pcall(function()
    return state:run("rexspaces_file_current", {
      session_id = "s-misc", block_id = "b-one",
    })
  end)
  assert(not ok or result == nil or
    (type(result) == "table" and
      (result.moved == nil or result.moved == false or result.moved == 0)))
  assert(#state.created == 0 and #state.transfers == 0)
end)

check("remote-host blocks cannot be filed or gathered", function()
  local state = fixture()
  local remote = window("w-remote", { "b-remote" })
  remote.layers[1].blocks[1].host_id = "remote-host"
  local local_window = window("w-local", { "b-local" })
  local_window.layers[1].blocks[1].host_id = "local-host"
  state:add_session("s-remote", "Remote", { remote })
  state:add_session("s-project", "Project", { local_window })
  state.pwds["b-remote"] = "/work/app"
  state.pwds["b-local"] = "/work/app"
  state.git_roots["/work/app"] = "/work/app"
  local plugin = state:setup()
  state.sessions["s-project"].label = plugin._internal.project_label("/work/app")

  local ok, result = pcall(function()
    return state:run("rexspaces_file_current", {
      session_id = "s-remote", block_id = "b-remote",
    })
  end)
  assert(not ok or result == nil or
    (type(result) == "table" and
      (result.moved == nil or result.moved == false or result.moved == 0)))
  assert(#state.created == 0 and #state.transfers == 0)

  local preview = state:run("rexspaces_gather_project", {
    session_id = "s-project", block_id = "b-local",
  })
  assert(type(preview) == "table" and preview.count == 0 and preview.moved == 0)
  assert(#preview.excluded == 1)
  assert(preview.excluded[1].window_id == "w-remote")
  assert(preview.excluded[1].reason:find("host", 1, true))
  assert(#state.created == 0 and #state.transfers == 0)
  assert(state:window("w-remote") == remote)
  local _, owner = state:window("w-remote")
  assert(owner.session_id == "s-remote")
  assert(state:call_count("server.status") > 0)
end)

check("gather previews before moving and skips mixed windows", function()
  local state = fixture()
  state:add_session("s-one", "Misc 1", { window("w-one", { "b-one" }) })
  state:add_session("s-two", "Misc 2", { window("w-two", { "b-two" }) })
  state:add_session("s-mixed", "Misc 3", { window("w-mixed", { "b-three", "b-other" }) })
  for _, id in ipairs({ "b-one", "b-two", "b-three" }) do
    state.pwds[id] = "/work/app"
  end
  state.pwds["b-other"] = "/work/other"
  state.git_roots["/work/app"] = "/work/app"
  state.git_roots["/work/other"] = "/work/other"
  state:setup()
  local ctx = { session_id = "s-one", block_id = "b-one" }

  local preview = state:run("rexspaces_gather_project", ctx)
  assert(type(preview) == "table" and preview.root == "/work/app")
  assert(preview.count == 2 and #preview.windows == 2)
  assert(preview.moved == 0)
  assert(#state.created == 0 and #state.transfers == 0 and #state.picks == 0)

  local moved = state:run("rexspaces_gather_project", ctx, { confirm = true })
  assert(type(moved) == "table" and moved.moved == 2)
  assert(#state.created == 1 and #state.transfers == 2)
  assert(state:window("w-mixed") ~= nil)
  local _, mixed_session = state:window("w-mixed")
  assert(mixed_session.session_id == "s-mixed")
end)

check("API origin remains headless even when a client ID is present", function()
  local state = fixture()
  state:add_session("s-misc", "Misc", { window("w-app", { "b-app" }) })
  state.pwds["b-app"] = "/work/app"
  state.git_roots["/work/app"] = "/work/app"
  state:setup()
  local ctx = {
    session_id = "s-misc", block_id = "b-app",
    client_id = "cli-client", origin = "api",
  }

  local preview = state:run("rexspaces_gather_project", ctx)
  assert(type(preview) == "table" and preview.count == 1 and preview.moved == 0)
  assert(#state.picks == 0 and #state.created == 0 and #state.transfers == 0)

  local result = state:run("rexspaces_gather_project", ctx, { confirm = true })
  assert(type(result) == "table" and result.moved == 1)
  assert(#state.picks == 0 and #state.transfers == 1)
  assert(#state.queued == 0, "API caller must not switch an unrelated client")
end)

check("interactive gather cancellation and stale source cause no transfer", function()
  local state = fixture()
  local current = window("w-current", { "b-current" })
  state:add_session("s-project", "Project", { current })
  state:add_session("s-source", "Misc", { window("w-candidate", { "b-candidate" }) })
  state:add_session("s-other", "Other", {})
  state.pwds["b-current"] = "/work/app"
  state.pwds["b-candidate"] = "/work/app"
  state.git_roots["/work/app"] = "/work/app"
  local plugin = state:setup()
  state.sessions["s-project"].label = plugin._internal.project_label("/work/app")
  local ctx = {
    session_id = "s-project", block_id = "b-current", client_id = "client-1",
  }

  state.pick_choice = nil
  local cancelled = state:run("rexspaces_gather_project", ctx)
  assert(type(cancelled) == "table" and cancelled.moved == 0)
  assert(#state.picks == 1 and #state.transfers == 0)

  state.pick_choice = "move"
  state.on_pick = function()
    assert(state:move("w-candidate", "s-source", "s-other"))
  end
  local result = state:run("rexspaces_gather_project", ctx)
  assert(type(result) == "table" and result.moved == 0)
  assert(#state.picks == 2 and #state.transfers == 0)
  assert(#state.created == 0)
  local _, owner = state:window("w-candidate")
  assert(owner.session_id == "s-other")

  state.on_pick = nil
  local confirmed = state:run("rexspaces_gather_project", ctx)
  assert(type(confirmed) == "table" and confirmed.moved == 1)
  assert(#state.picks == 3 and #state.transfers == 1)
  assert(state.transfers[1].session_id == "s-other")
  assert(state.transfers[1].to_session_id == "s-project")
end)

print("rexspaces Lua behavior: ok")
