-- Rex Kube Lens. The zsh adapter supplies resource metadata; this module
-- creates and reuses native Rex terminal blocks. Loading it starts nothing.
local M = { _internal = {} }

local TERMINAL = "com.superlogical.terminal"
local SHELL = TERMINAL .. ".shell"
local ENV = "/usr/bin/env"
local DEFAULT_NODE_IMAGE = "busybox:1.36.1"

local PROFILES = { pod = true, pod_status = true, status = true,
  rollout = true, node = true }
local WORKLOADS = { deployment = true, statefulset = true, daemonset = true }
local OBSERVE_FIELDS = { profile = true, kind = true, name = true,
  context = true, namespace = true, kubectl = true, cwd = true,
  kubeconfig = true, container = true, aws_profile = true,
  path = true, home = true, aws_config_file = true,
  aws_shared_credentials_file = true, google_application_credentials = true,
  azure_config_dir = true, aws_region = true }
local NODE_FIELDS = { kind = true, name = true, context = true,
  namespace = true, kubectl = true, cwd = true,
  kubeconfig = true, aws_profile = true, path = true, home = true,
  aws_config_file = true, aws_shared_credentials_file = true,
  google_application_credentials = true, azure_config_dir = true,
  aws_region = true }

local function fail(message)
  error("rexkube: " .. tostring(message), 0)
end

local function must(result, err, operation)
  if result == nil or result == false then
    fail(operation .. ": " .. tostring(err or "no result"))
  end
  return result
end

local function required_text(value, field, max_len)
  if type(value) ~= "string" or value == "" or #value > max_len
      or value:find("[%c]") then
    fail(field .. " must be nonempty printable text of at most " .. max_len .. " bytes")
  end
  return value
end

local function dns_name(value, field, max_len, allow_dots)
  required_text(value, field, max_len)
  if not value:match("^[a-z0-9][a-z0-9.%-]*$")
      or value:sub(-1):match("[.%-]") then
    fail(field .. " must be a lowercase Kubernetes name")
  end
  if not allow_dots and value:find("%.") then
    fail(field .. " must be a DNS label")
  end
  for part in (value .. "."):gmatch("(.-)%.") do
    if part == "" or #part > 63 or part:sub(1, 1) == "-"
        or part:sub(-1) == "-" then
      fail(field .. " has an invalid DNS component")
    end
  end
  return value
end

local function kubeconfig_paths(value)
  if value == nil or value == "" then return nil end
  required_text(value, "kubeconfig", 4096)
  for path in (value .. ":"):gmatch("(.-):") do
    if path == "" or path:sub(1, 1) ~= "/" then
      fail("kubeconfig must be an absolute path or colon-separated absolute paths")
    end
  end
  return value
end

local function optional_absolute_path(value, field)
  if value == nil or value == "" then return nil end
  required_text(value, field, 2048)
  if value:sub(1, 1) ~= "/" then fail(field .. " must be an absolute path") end
  return value
end

local function optional_text(value, field, max_len)
  if value == nil or value == "" then return nil end
  return required_text(value, field, max_len)
end

local function validate_meta(args, node_shell)
  if type(args) ~= "table" then fail("action arguments must be a table") end
  local fields = node_shell and NODE_FIELDS or OBSERVE_FIELDS
  for key in pairs(args) do
    if not fields[key] then fail("unexpected argument: " .. tostring(key)) end
  end

  local meta = {}
  if not node_shell then
    meta.profile = required_text(args.profile, "profile", 32)
    if not PROFILES[meta.profile] then fail("unsupported profile: " .. meta.profile) end
  end
  meta.kind = required_text(args.kind, "kind", 63)
  if not meta.kind:match("^[a-z][a-z0-9.%-]*$")
      or meta.kind:sub(-1):match("[.%-]") then
    fail("kind must be a canonical lowercase resource kind")
  end
  meta.name = dns_name(args.name, "name", 253, true)
  meta.context = required_text(args.context, "context", 256)
  if meta.context:sub(1, 1) == "-" then fail("context cannot start with '-'") end
  meta.namespace = args.namespace or ""
  if type(meta.namespace) ~= "string" then fail("namespace must be a string") end
  if meta.namespace ~= "" then dns_name(meta.namespace, "namespace", 63, false) end
  meta.kubectl = required_text(args.kubectl, "kubectl", 2048)
  if meta.kubectl:sub(1, 1) ~= "/" then fail("kubectl must be an absolute path") end
  meta.cwd = required_text(args.cwd, "cwd", 2048)
  if meta.cwd:sub(1, 1) ~= "/" then fail("cwd must be an absolute path") end
  meta.kubeconfig = kubeconfig_paths(args.kubeconfig)
  meta.path = optional_text(args.path, "path", 8192)
  meta.home = optional_absolute_path(args.home, "home")
  meta.aws_config_file = optional_absolute_path(args.aws_config_file,
    "aws_config_file")
  meta.aws_shared_credentials_file = optional_absolute_path(
    args.aws_shared_credentials_file, "aws_shared_credentials_file")
  meta.google_application_credentials = optional_absolute_path(
    args.google_application_credentials, "google_application_credentials")
  meta.azure_config_dir = optional_absolute_path(args.azure_config_dir,
    "azure_config_dir")
  meta.aws_region = optional_text(args.aws_region, "aws_region", 128)
  meta.aws_profile = optional_text(args.aws_profile, "aws_profile", 128)
  if args.container ~= nil and args.container ~= "" then
    meta.container = dns_name(args.container, "container", 63, false)
  end

  if node_shell then
    if meta.kind ~= "node" then fail("node_shell requires kind=node") end
  elseif meta.profile == "node" then
    if meta.kind ~= "node" then fail("node profile requires kind=node") end
  elseif meta.profile == "pod" or meta.profile == "pod_status" then
    if meta.kind ~= "pod" then fail(meta.profile .. " profile requires kind=pod") end
  elseif meta.profile == "rollout" then
    if not WORKLOADS[meta.kind] then fail("rollout requires a workload kind") end
  end
  if meta.kind ~= "node" and meta.namespace == "" then
    fail("namespace is required for namespaced resources")
  end
  return meta
end
M._internal.validate_meta = validate_meta

-- The label is a short display name plus a stable hash of the full identity.
-- Multipliers stay below Lua 5.1's exact-integer limit for 32-bit state.
local function hash(text)
  local a, b = 5381, 2166136261
  for i = 1, #text do
    local byte = text:byte(i)
    a = (a * 33 + byte) % 4294967296
    b = (b * 65599 + byte) % 4294967296
  end
  return string.format("%08x%08x", a, b)
end

local function display(value, limit)
  return value:gsub("[^%w._%-]", "_"):sub(1, limit)
end

local function panel_label(source_window, meta, role)
  local identity = table.concat({ source_window or "no-window", meta.context,
    meta.kind == "node" and "cluster" or meta.namespace, meta.kind, meta.name,
    role, meta.kubeconfig or "", meta.path or "", meta.home or "",
    meta.aws_config_file or "", meta.aws_shared_credentials_file or "",
    meta.google_application_credentials or "", meta.azure_config_dir or "",
    meta.aws_region or "", meta.aws_profile or "",
    role == "pod_logs" and (meta.container or "") or "",
    role == "node_debug" and (meta.node_image or "") or "" }, "\0")
  return "rexkube:" .. role .. ":" .. display(meta.kind, 12) .. "/"
    .. display(meta.name, 22) .. "@" .. display(meta.context, 16)
    .. ":" .. hash(identity)
end
M._internal.panel_label = panel_label

local function command_prefix(meta, namespaced)
  local argv = { ENV, "REXKUBE_AUTOPANEL=1" }
  if meta.kubeconfig then argv[#argv + 1] = "KUBECONFIG=" .. meta.kubeconfig end
  if meta.path then argv[#argv + 1] = "PATH=" .. meta.path end
  if meta.home then argv[#argv + 1] = "HOME=" .. meta.home end
  if meta.aws_config_file then
    argv[#argv + 1] = "AWS_CONFIG_FILE=" .. meta.aws_config_file
  end
  if meta.aws_shared_credentials_file then
    argv[#argv + 1] = "AWS_SHARED_CREDENTIALS_FILE=" .. meta.aws_shared_credentials_file
  end
  if meta.google_application_credentials then
    argv[#argv + 1] = "GOOGLE_APPLICATION_CREDENTIALS=" .. meta.google_application_credentials
  end
  if meta.azure_config_dir then
    argv[#argv + 1] = "AZURE_CONFIG_DIR=" .. meta.azure_config_dir
  end
  if meta.aws_region then argv[#argv + 1] = "AWS_REGION=" .. meta.aws_region end
  if meta.aws_profile then argv[#argv + 1] = "AWS_PROFILE=" .. meta.aws_profile end
  argv[#argv + 1] = meta.kubectl
  argv[#argv + 1] = "--context"
  argv[#argv + 1] = meta.context
  if namespaced then
    argv[#argv + 1] = "--namespace"
    argv[#argv + 1] = meta.namespace
  end
  return argv
end

local function append(argv, ...)
  local parts = { ... }
  for _, part in ipairs(parts) do argv[#argv + 1] = part end
  return argv
end

local function observer_argv(meta, role)
  local namespaced = role ~= "node_status" and role ~= "node_pods"
    and role ~= "node_debug" and meta.kind ~= "node"
  local argv = command_prefix(meta, namespaced)
  if role == "pod_status" then
    return append(argv, "get", "pod", meta.name, "--watch", "-o", "wide")
  elseif role == "pod_logs" then
    append(argv, "logs", "pod/" .. meta.name, "--follow", "--tail=100", "--timestamps=true")
    if meta.container then append(argv, "--container", meta.container) end
    return argv
  elseif role == "status" then
    return append(argv, "get", meta.kind, meta.name, "--watch", "-o", "wide")
  elseif role == "rollout" then
    return append(argv, "rollout", "status", meta.kind .. "/" .. meta.name,
      "--watch=true", "--timeout=5m")
  elseif role == "node_status" then
    return append(argv, "get", "node", meta.name, "--watch", "-o", "wide")
  elseif role == "node_pods" then
    return append(argv, "get", "pods", "--all-namespaces",
      "--field-selector=spec.nodeName=" .. meta.name, "--watch", "-o", "wide")
  end
  fail("unknown panel role " .. tostring(role))
end
M._internal.observer_argv = observer_argv

local function debug_argv(meta, image)
  return append(command_prefix(meta, false), "debug", "node/" .. meta.name,
    "-it", "--image=" .. image, "--", "/bin/sh")
end
M._internal.debug_argv = debug_argv

local function source_context(ctx)
  ctx = ctx or {}
  local request = ctx.session_id and { session_id = ctx.session_id } or {}
  local view, err = rex.session.view(request)
  view = must(view, err, "session.view")
  local session_id = view.session_id or ctx.session_id
  if not session_id then fail("cannot determine the source Rex session") end

  local window, block
  if ctx.block_id then
    for _, candidate in ipairs(view.windows or {}) do
      for _, layer in ipairs(candidate.layers or {}) do
        for _, item in ipairs(layer.blocks or {}) do
          if item.block_id == ctx.block_id then
            window, block = candidate, item
          end
        end
      end
    end
    if not window then fail("source block is not in the current session") end
  else
    for _, candidate in ipairs(view.windows or {}) do
      if candidate.window_id == view.active_window_id then window = candidate end
    end
    if window then
      for _, layer in ipairs(window.layers or {}) do
        for _, item in ipairs(layer.blocks or {}) do
          if item.block_id == window.focused_block_id then block = item end
        end
      end
    end
  end
  if not block or block.creator_name ~= TERMINAL then
    fail("source block is not a Rex terminal")
  end
  if not block.host_id then
    fail("source terminal host cannot be verified")
  end
  local status, status_err = rex.call("server.status", {})
  status = must(status, status_err, "server.status")
  if not status.host_id or status.host_id ~= block.host_id then
    fail("source terminal is on another or unverifiable host")
  end
  return { session_id = session_id, window_id = window and window.window_id,
    anchor_id = block and block.block_id }
end

local function block_is_exited(session_id, block_id)
  local ok, process = pcall(rex.block.call, TERMINAL, "process", {
    session_id = session_id, block_id = block_id,
  })
  return ok and type(process) == "table" and not process.child
    and process.last_exit ~= nil
end

local function find_panel(session_id, window_id, label, anchor_id)
  local list, err = rex.session.list_blocks({ session_id = session_id })
  list = must(list, err, "session.list_blocks")
  for _, block in ipairs(list.blocks or {}) do
    if block.label == label and block.block_id
        and ((block.placement == "placed" and block.window_id == window_id)
          or (block.placement == "detached" and anchor_id)) then
      if block_is_exited(session_id, block.block_id) then
        local stale = label .. ":stale:" .. block.block_id:sub(-6)
        local changed, label_err = rex.session.set_block_label({
          session_id = session_id, block_id = block.block_id, label = stale,
        })
        must(changed, label_err, "session.set_block_label")
      elseif block.placement == "detached" then
        local moved, move_err = rex.session.move_block({
          session_id = session_id, block_id = block.block_id,
          anchor_block_id = anchor_id, direction = "horizontal", side = "after",
          ratio = 0.65,
        })
        must(moved, move_err, "session.move_block")
        return block.block_id, true
      else
        return block.block_id, true
      end
    end
  end
  return nil, false
end

local function make_panel(source, meta, role, argv, anchor_id, direction, focus)
  local label = panel_label(source.window_id, meta, role)
  local block_id, reused = find_panel(source.session_id, source.window_id,
    label, anchor_id)
  if block_id then
    if focus then
      local focused, focus_err = rex.session.focus_block({
        session_id = source.session_id, block_id = block_id,
      })
      must(focused, focus_err, "session.focus_block")
    end
    return { role = role, block_id = block_id, label = label,
      reused = true, created = false, window_id = source.window_id }
  end

  local layout = rex.layout.block({
    flavor = SHELL, label = label,
    options = { shell = "none", command = argv, cwd = meta.cwd,
      exit = { on_completion = false } },
  })
  local result, err
  if anchor_id then
    result, err = rex.session.new_split({
      session_id = source.session_id, anchor_id = anchor_id,
      direction = direction or "horizontal", side = "after",
      ratio = direction == "vertical" and 0.5 or 0.65,
      focus = focus == true, layout = layout,
    })
  else
    result, err = rex.session.new_window({
      session_id = source.session_id,
      window_label = "Kubernetes " .. meta.kind .. "/" .. meta.name:sub(1, 80),
      focus = focus == true, layout = layout,
    })
  end
  result = must(result, err, anchor_id and "session.new_split" or "session.new_window")
  local created_id = result.block_ids and result.block_ids[1]
  if not created_id then fail("Rex did not return the observation block ID") end
  return { role = role, block_id = created_id, label = label,
    reused = false, created = true,
    window_id = result.window_id or source.window_id }
end

local function observe_validated(source, meta)
  local result = { session_id = source.session_id, window_id = source.window_id,
    profile = meta.profile, panels = {} }
  local roles
  if meta.profile == "pod" then roles = { "pod_status", "pod_logs" }
  elseif meta.profile == "pod_status" then roles = { "pod_status" }
  elseif meta.profile == "status" then roles = { "status" }
  elseif meta.profile == "rollout" then roles = { "rollout" }
  else roles = { "node_status", "node_pods" } end

  local anchor = source.anchor_id
  for index, role in ipairs(roles) do
    local panel = make_panel(source, meta, role, observer_argv(meta, role),
      anchor, index == 1 and "horizontal" or "vertical", false)
    result.panels[#result.panels + 1] = panel
    if not result.window_id then result.window_id = panel.window_id end
    if index == 1 then anchor = panel.block_id end
  end
  return result
end

function M.observe(ctx, args)
  local meta = validate_meta(args, false)
  local source = source_context(ctx)
  return observe_validated(source, meta)
end

local function node_image(value)
  value = value or DEFAULT_NODE_IMAGE
  required_text(value, "node_image", 256)
  if not value:match("^[%w._/:@%-]+$") then
    fail("node_image contains unsupported characters")
  end
  return value
end

function M.node_shell(ctx, args, image)
  local meta = validate_meta(args, true)
  local safe_image = node_image(image)
  local source = source_context(ctx)
  meta.profile = "node"
  meta.node_image = safe_image
  local observed = observe_validated(source, meta)
  local debug = make_panel(source, meta, "node_debug", debug_argv(meta,
    safe_image), source.anchor_id or observed.panels[1].block_id,
    "horizontal", true)
  observed.profile = "node_shell"
  observed.panels[#observed.panels + 1] = debug
  return observed
end

---@param opts? table
---@param ctx? AmberPluginContext
function M.setup(opts, ctx)
  opts = opts or {}
  local image = node_image(opts.node_image)
  rex.action({
    name = "rexkube_observe",
    title = "Rex Kube Lens: Observe Resource",
    description = "Open or reuse read-only Kubernetes observation panes.",
    category = "Kubernetes",
    args = { profile = "string", kind = "string", name = "string",
      context = "string", namespace = "string", kubectl = "string",
      cwd = "string", kubeconfig = "string?", container = "string?",
      aws_profile = "string?", path = "string?", home = "string?",
      aws_config_file = "string?", aws_shared_credentials_file = "string?",
      google_application_credentials = "string?", azure_config_dir = "string?",
      aws_region = "string?" },
    run = function(action_ctx, args) return M.observe(action_ctx, args) end,
  })
  rex.action({
    name = "rexkube_node_shell",
    title = "Rex Kube Lens: Debug Node Shell",
    description = "Explicitly start kubectl debug on a node and show its observers.",
    category = "Kubernetes",
    args = { kind = "string", name = "string", context = "string",
      namespace = "string", kubectl = "string", cwd = "string",
      kubeconfig = "string?", aws_profile = "string?", path = "string?",
      home = "string?", aws_config_file = "string?",
      aws_shared_credentials_file = "string?",
      google_application_credentials = "string?", azure_config_dir = "string?",
      aws_region = "string?" },
    run = function(action_ctx, args) return M.node_shell(action_ctx, args, image) end,
  })
end

return M
