local api, fs, uv = vim.api, vim.fs, vim.uv
local icons = require("config.icons")
local M = {}
local sidebars = {}
local clipboard = {}
local git_namespace = api.nvim_create_namespace("config.explorer.git")
local clipboard_namespace = api.nvim_create_namespace("config.explorer.clipboard")
local hidden_names = {
  __pycache__ = true,
  ["dprint.json"] = true,
  ["dump.rdb"] = true,
  node_modules = true,
  ["uv.lock"] = true,
  vendor = true,
}

local function is_hidden(name)
  return hidden_names[name] or vim.startswith(name, ".") or vim.endswith(name, ".dvc")
end

local function is_git_dir(path)
  return vim.endswith(path, "/.git") or path:find("/.git/", 1, true) ~= nil
end

local function close_handle(handle)
  if handle and not handle:is_closing() then
    handle:stop()
    handle:close()
  end
end

local function start_watcher(path, callback)
  local handle = uv.new_fs_event()
  if not handle then
    return
  end
  if not handle:start(path, {}, callback) then
    close_handle(handle)
    return
  end
  return handle
end

local function resolve_git_dir(root)
  local dot_git = root and fs.joinpath(root, ".git")
  local stat = dot_git and uv.fs_stat(dot_git)
  if not stat then
    return
  end
  if stat.type == "directory" then
    return dot_git
  end
  local ok, lines = pcall(vim.fn.readfile, dot_git, "", 1)
  local target = ok and lines[1] and lines[1]:match("^gitdir:%s*(.+)$")
  if target then
    return vim.startswith(target, "/") and target or fs.normalize(fs.joinpath(root, target))
  end
end

local function editing_window(sidebar)
  local function is_editor(win)
    return win ~= sidebar.win and vim.fn.win_gettype(win) == "" and vim.bo[api.nvim_win_get_buf(win)].buftype == ""
  end

  local tab = api.nvim_get_current_tabpage()
  local origin = sidebar.origin
  if api.nvim_win_is_valid(origin) and api.nvim_win_get_tabpage(origin) == tab and is_editor(origin) then
    return origin
  end
  return vim.iter(api.nvim_tabpage_list_wins(tab)):find(is_editor)
end

local function context()
  local win = api.nvim_get_current_win()
  local sidebar = sidebars[api.nvim_get_current_tabpage()]
  if sidebar and win == sidebar.win then
    win = editing_window(sidebar) or win
  end
  local buf = api.nvim_win_get_buf(win)
  local file = vim.bo[buf].buftype == "" and api.nvim_buf_get_name(buf) or ""
  return vim.fn.getcwd(api.nvim_win_get_number(win)), file ~= "" and file or nil
end

local function git_root(dir)
  while true do
    if uv.fs_stat(fs.joinpath(dir, ".git")) then
      return dir
    end
    local parent = fs.dirname(dir)
    if parent == dir then
      return
    end
    dir = parent
  end
end

local function project_dir(cwd, file)
  return git_root(file and fs.dirname(file) or cwd) or cwd
end

function M.root()
  return project_dir(context())
end

local function highlight_git(sidebar)
  local buf = sidebar.buf
  api.nvim_buf_clear_namespace(buf, git_namespace, 0, -1)
  for row, entry in ipairs(sidebar.entries) do
    local group = not entry.up and sidebar.git_status[entry.path]
    if group then
      api.nvim_buf_set_extmark(buf, git_namespace, row - 1, entry.name_col, {
        end_col = entry.name_end_col,
        hl_group = group,
      })
    end
  end
end

local function highlight_clipboard(sidebar)
  local buf = sidebar.buf
  api.nvim_buf_clear_namespace(buf, clipboard_namespace, 0, -1)
  for row, entry in ipairs(sidebar.entries) do
    local action = not entry.up and clipboard[entry.path]
    if action then
      api.nvim_buf_set_extmark(buf, clipboard_namespace, row - 1, 0, {
        virt_text = {
          { action == "cut" and " [cut]" or " [copy]", action == "cut" and "DiagnosticError" or "DiagnosticInfo" },
        },
        virt_text_pos = "eol",
      })
    end
  end
end

local function refresh_clipboard()
  for _, sidebar in pairs(sidebars) do
    if api.nvim_buf_is_valid(sidebar.buf) then
      highlight_clipboard(sidebar)
    end
  end
end

local function copy_path(src, dst)
  local stat = assert(uv.fs_lstat(src))
  if stat.type == "link" then
    assert(uv.fs_symlink(assert(uv.fs_readlink(src)), dst))
  elseif stat.type == "directory" then
    vim.fn.mkdir(dst, "p")
    local handle = assert(uv.fs_scandir(src))
    for name in uv.fs_scandir_next, handle do
      copy_path(fs.joinpath(src, name), fs.joinpath(dst, name))
    end
  else
    assert(uv.fs_copyfile(src, dst))
  end
end

local function rename_buffers(old, new)
  local prefix = old .. "/"
  for _, buf in ipairs(api.nvim_list_bufs()) do
    local name = api.nvim_buf_get_name(buf)
    if name == old then
      pcall(api.nvim_buf_set_name, buf, new)
    elseif vim.startswith(name, prefix) then
      pcall(api.nvim_buf_set_name, buf, new .. name:sub(#old + 1))
    end
  end
end

local function target_dir(sidebar, entry)
  if not entry or entry.up then
    return sidebar.dir
  end
  return entry.directory and entry.path or fs.dirname(entry.path)
end

local flush_refresh
local function schedule_refresh(sidebar, dir, git)
  if dir then
    sidebar.dirty_dirs[dir] = true
  end
  if git then
    sidebar.dirty_git = true
  end
  if sidebar.timer:is_closing() then
    return
  end
  sidebar.timer:start(
    150,
    0,
    vim.schedule_wrap(function()
      flush_refresh(sidebar)
    end)
  )
end

local function sync_git_watcher(sidebar, root)
  local git_dir = resolve_git_dir(root)
  if git_dir == sidebar.git_watch_dir then
    return
  end
  close_handle(sidebar.git_watcher)
  sidebar.git_watcher, sidebar.git_watch_dir = nil, git_dir
  if not git_dir then
    return
  end
  sidebar.git_watcher = start_watcher(git_dir, function(err, fname)
    if err then
      close_handle(sidebar.git_watcher)
      sidebar.git_watcher, sidebar.git_watch_dir = nil, nil
      return
    end
    if fname and vim.endswith(fname, ".lock") then
      return
    end
    schedule_refresh(sidebar, nil, true)
  end)
end

local function sync_watchers(sidebar, visible)
  for dir in pairs(sidebar.listings) do
    if not visible[dir] then
      sidebar.listings[dir] = nil
    end
  end
  for dir, handle in pairs(sidebar.watchers) do
    if not visible[dir] then
      close_handle(handle)
      sidebar.watchers[dir] = nil
    end
  end
  for dir in pairs(visible) do
    if not sidebar.watchers[dir] and not is_git_dir(dir) then
      sidebar.watchers[dir] = start_watcher(dir, function(err, fname)
        if err then
          close_handle(sidebar.watchers[dir])
          sidebar.watchers[dir] = nil
          schedule_refresh(sidebar, fs.dirname(dir), true)
          return
        end
        local visible_change = not fname or sidebar.show_hidden or not is_hidden(fname)
        local git_change = fname ~= ".git"
        if visible_change or git_change then
          schedule_refresh(sidebar, visible_change and dir or nil, git_change)
        end
      end)
    end
  end
end

local function stop_watchers(sidebar)
  for dir, handle in pairs(sidebar.watchers) do
    close_handle(handle)
    sidebar.watchers[dir] = nil
  end
  close_handle(sidebar.git_watcher)
  sidebar.git_watcher, sidebar.git_watch_dir = nil, nil
  close_handle(sidebar.timer)
end

local function refresh_git(sidebar)
  local root = git_root(sidebar.dir)
  if root ~= sidebar.git_root then
    sidebar.git_root, sidebar.git_status = root, {}
    highlight_git(sidebar)
  end
  sync_git_watcher(sidebar, root)
  if not root or vim.fn.executable("git") == 0 then
    return
  end

  local request = {}
  sidebar.git_request = request
  require("config.explorer_git").status(root, function(status)
    if sidebar.git_request == request and sidebar.git_root == root and api.nvim_buf_is_valid(sidebar.buf) then
      sidebar.git_status = status
      highlight_git(sidebar)
    end
  end)
end

local function scan(dir, show_hidden, quiet)
  local handle, err = uv.fs_scandir(dir)
  if not handle then
    if not quiet then
      vim.notify(err, vim.log.levels.WARN)
    end
    return
  end

  local entries = {}
  for name, kind in uv.fs_scandir_next, handle do
    if show_hidden or not is_hidden(name) then
      local path = fs.joinpath(dir, name)
      entries[#entries + 1] = {
        name = name,
        path = path,
        directory = kind == "directory" or (kind == "link" and vim.fn.isdirectory(path) == 1),
        target = kind == "link" and uv.fs_readlink(path) or nil,
      }
    end
  end
  table.sort(entries, function(a, b)
    if a.directory ~= b.directory then
      return a.directory
    end
    return a.name < b.name
  end)

  return entries
end

local function same_entries(a, b)
  if not a or not b or #a ~= #b then
    return false
  end
  for i = 1, #a do
    if a[i].name ~= b[i].name or a[i].directory ~= b[i].directory or a[i].target ~= b[i].target then
      return false
    end
  end
  return true
end

local function reveal(sidebar, path)
  local ancestors = {}
  for parent in fs.parents(path) do
    if parent == sidebar.dir then
      for _, ancestor in ipairs(ancestors) do
        sidebar.expanded[ancestor] = true
      end
      return
    end
    ancestors[#ancestors + 1] = parent
  end
end

local function render(sidebar, selected, fallback_row)
  local row
  local lines, entries, visible = {}, {}, {}
  local function add(entry, prefix)
    local suffix = entry.directory and "/" or ""
    local name = vim.fn.strtrans(entry.name) .. suffix
    local line = prefix .. name
    entry.name_col, entry.name_end_col = #prefix, #line
    if entry.target then
      line = line .. " → " .. vim.fn.strtrans(entry.target)
    end
    lines[#lines + 1] = line
    entries[#entries + 1] = entry
    if entry.path == selected then
      row = #lines
    end
  end

  local function visit(dir, indent)
    visible[dir] = true
    if not sidebar.listings[dir] then
      sidebar.listings[dir] = scan(dir, sidebar.show_hidden) or {}
    end
    for _, entry in ipairs(sidebar.listings[dir]) do
      local expanded = entry.directory and sidebar.expanded[entry.path]
      local icon = entry.directory and icons.folder(expanded) or icons.file(entry.name)
      add(entry, indent .. icon .. " ")
      if expanded then
        visit(entry.path, indent .. "  ")
      end
    end
  end

  local dir = sidebar.dir
  local parent = fs.dirname(dir)
  if parent ~= dir then
    add({ name = "..", path = parent, directory = true, up = true }, "  ")
  end
  visit(dir, "")
  sidebar.entries = entries
  vim.bo[sidebar.buf].modifiable = true
  api.nvim_buf_set_lines(sidebar.buf, 0, -1, false, lines)
  vim.bo[sidebar.buf].modifiable = false
  highlight_git(sidebar)
  highlight_clipboard(sidebar)
  local title = vim.fn.strtrans(vim.fn.fnamemodify(dir, ":~")):gsub("%%", "%%%%")
  vim.wo[sidebar.win].winbar = title
  api.nvim_win_set_cursor(sidebar.win, { row or math.max(1, math.min(fallback_row or 1, math.max(1, #lines))), 0 })
  sync_watchers(sidebar, visible)
end

local function refresh_tree(sidebar, dirs)
  local changed = false
  local dir = sidebar.dir
  while not uv.fs_stat(dir) do
    local parent = fs.dirname(dir)
    if parent == dir then
      return
    end
    dir = parent
  end
  if dir ~= sidebar.dir then
    sidebar.dir, sidebar.listings, changed = dir, {}, true
  else
    for _, target in ipairs(vim.tbl_keys(dirs or sidebar.listings)) do
      if sidebar.listings[target] then
        local entries = scan(target, sidebar.show_hidden, true)
        if not entries then
          sidebar.listings[target], sidebar.expanded[target], changed = nil, nil, true
          local parent = fs.dirname(target)
          if sidebar.listings[parent] then
            sidebar.listings[parent] = scan(parent, sidebar.show_hidden, true) or {}
          end
        elseif not same_entries(sidebar.listings[target], entries) then
          sidebar.listings[target], changed = entries, true
        end
      end
    end
  end
  if changed then
    local row = api.nvim_win_get_cursor(sidebar.win)[1]
    local entry = sidebar.entries[row]
    render(sidebar, entry and entry.path, row)
  end
end

function flush_refresh(sidebar)
  if
    sidebars[sidebar.tab] ~= sidebar
    or not api.nvim_buf_is_valid(sidebar.buf)
    or not api.nvim_win_is_valid(sidebar.win)
  then
    return
  end
  if api.nvim_get_current_tabpage() ~= sidebar.tab then
    return
  end
  local dirs, git = sidebar.dirty_dirs, sidebar.dirty_git
  sidebar.dirty_dirs, sidebar.dirty_git = {}, false
  if next(dirs) then
    refresh_tree(sidebar, dirs)
  end
  if git then
    refresh_git(sidebar)
  end
end

local browse
local function create_sidebar(tab, origin)
  local buf = api.nvim_create_buf(false, true)
  vim.bo[buf].bufhidden = "wipe"
  local win = api.nvim_open_win(buf, true, { split = "left", win = -1, width = 32 })
  vim.wo[win].number = false
  vim.wo[win].relativenumber = false
  vim.wo[win].signcolumn = "no"
  vim.wo[win].colorcolumn = ""
  vim.wo[win].wrap = false
  vim.wo[win].winfixwidth = true
  vim.wo[win].winfixbuf = true

  local sidebar = {
    tab = tab,
    buf = buf,
    win = win,
    origin = origin,
    expanded = {},
    git_status = {},
    watchers = {},
    dirty_dirs = {},
    timer = assert(uv.new_timer()),
  }
  sidebars[tab] = sidebar
  api.nvim_create_autocmd("BufWipeout", {
    buffer = buf,
    once = true,
    callback = function()
      stop_watchers(sidebar)
      sidebars[tab] = nil
    end,
  })

  local function selected_entry()
    return sidebar.entries[api.nvim_win_get_cursor(win)[1]]
  end

  local function reload()
    local entry = selected_entry()
    browse(sidebar.dir, entry and entry.path)
  end

  local function map(lhs, rhs, desc)
    vim.keymap.set("n", lhs, rhs, { buffer = buf, desc = desc })
  end

  local function open(cmd)
    local entry = selected_entry()
    if not entry then
      return
    end
    if entry.up then
      if not cmd then
        browse(entry.path, sidebar.dir)
      end
      return
    end
    if entry.directory then
      if not cmd then
        sidebar.expanded[entry.path] = not sidebar.expanded[entry.path] or nil
        render(sidebar, entry.path)
      end
      return
    end

    if cmd == "tabedit" then
      vim.cmd.tabedit({ args = { entry.path }, magic = { file = false, bar = false } })
      return
    end
    local editor = editing_window(sidebar)
    if not editor then
      editor = api.nvim_open_win(api.nvim_create_buf(true, false), false, { split = "right", win = win })
      cmd = "edit"
    end
    api.nvim_set_current_win(editor)
    vim.cmd[cmd or "edit"]({ args = { entry.path }, magic = { file = false, bar = false } })
  end

  local function add_entry(as_dir)
    local base = target_dir(sidebar, selected_entry())
    vim.ui.input({ prompt = as_dir and "Add directory: " or "Add: " }, function(name)
      if not name or name == "" then
        return
      end
      local is_dir = as_dir or vim.endswith(name, "/")
      local dst = fs.normalize(fs.joinpath(base, name))
      if uv.fs_lstat(dst) then
        vim.notify("Already exists: " .. dst, vim.log.levels.WARN)
        return
      end
      if is_dir then
        vim.fn.mkdir(dst, "p")
      else
        vim.fn.mkdir(fs.dirname(dst), "p")
        assert(uv.fs_close(assert(uv.fs_open(dst, "wx", 420))))
      end
      browse(sidebar.dir, dst)
    end)
  end

  local function relocate(mode)
    local entry = selected_entry()
    if not entry or entry.up then
      return
    end
    local is_rename = mode == "rename"
    local base = is_rename and fs.dirname(entry.path) or sidebar.dir
    local default = is_rename and entry.name or (fs.relpath(sidebar.dir, entry.path) or entry.name)
    local prompts = { rename = "Rename: ", move = "Move to: ", copy = "Copy to: " }
    vim.ui.input({ prompt = prompts[mode], default = default }, function(input)
      if not input or input == "" or input == default then
        return
      end
      local dst = vim.startswith(input, "/") and fs.normalize(input) or fs.normalize(fs.joinpath(base, input))
      local stat = uv.fs_stat(dst)
      if not is_rename and stat and stat.type == "directory" then
        dst = fs.joinpath(dst, entry.name)
      end
      if dst == entry.path or vim.startswith(dst, entry.path .. "/") then
        vim.notify("Invalid destination: " .. dst, vim.log.levels.WARN)
        return
      end
      if uv.fs_lstat(dst) and not (is_rename and dst:lower() == entry.path:lower()) then
        vim.notify("Already exists: " .. dst, vim.log.levels.WARN)
        return
      end
      vim.fn.mkdir(fs.dirname(dst), "p")
      if mode == "copy" then
        copy_path(entry.path, dst)
      else
        assert(uv.fs_rename(entry.path, dst))
        rename_buffers(entry.path, dst)
        if clipboard[entry.path] then
          clipboard[dst], clipboard[entry.path] = clipboard[entry.path], nil
        end
      end
      browse(sidebar.dir, dst)
    end)
  end

  local function mark_clipboard(action)
    local entry = selected_entry()
    if not entry or entry.up then
      return
    end
    clipboard[entry.path] = clipboard[entry.path] == action and nil or action
    refresh_clipboard()
  end

  local function jump_git(step)
    local n = #sidebar.entries
    if n == 0 then
      return
    end
    local cur = api.nvim_win_get_cursor(win)[1]
    for i = 1, n do
      local row = ((cur - 1 + i * step) % n) + 1
      local entry = sidebar.entries[row]
      local hl = not entry.up and sidebar.git_status[entry.path]
      if hl and hl ~= "Comment" and not (entry.directory and sidebar.expanded[entry.path]) then
        api.nvim_win_set_cursor(win, { row, 0 })
        return
      end
    end
  end

  map("<CR>", function()
    open()
  end, "Open file or toggle folder")
  vim.keymap.set({ "n", "i" }, "<2-LeftMouse>", function()
    local pos = vim.fn.getmousepos()
    if pos.winid == win and pos.line > 0 and vim.fn.screenpos(win, pos.line, 1).row == pos.screenrow then
      vim.cmd.stopinsert()
      api.nvim_win_set_cursor(win, { pos.line, 0 })
      open()
    end
  end, { buffer = buf, desc = "Open file or toggle folder" })
  map("s", function()
    open("vsplit")
  end, "Open in vertical split")
  map("S", function()
    open("split")
  end, "Open in horizontal split")
  map("t", function()
    open("tabedit")
  end, "Open in new tab")

  map(".", function()
    local entry = selected_entry()
    if entry and entry.directory then
      browse(entry.path)
    end
  end, "Set tree root to folder")
  map("<BS>", function()
    browse(fs.dirname(sidebar.dir), sidebar.dir)
  end, "Parent directory")
  map("C", function()
    local entry = selected_entry()
    if not entry or entry.up then
      return
    end
    local dir = (entry.directory and sidebar.expanded[entry.path]) and entry.path or fs.dirname(entry.path)
    if sidebar.expanded[dir] then
      sidebar.expanded[dir] = nil
      render(sidebar, dir)
    end
  end, "Collapse folder")
  map("z", function()
    local entry = selected_entry()
    local top = entry and entry.path
    if top then
      while fs.dirname(top) ~= sidebar.dir and fs.dirname(top) ~= top do
        top = fs.dirname(top)
      end
    end
    sidebar.expanded = {}
    render(sidebar, top)
  end, "Collapse all folders")
  map("]g", function()
    jump_git(1)
  end, "Next git change")
  map("[g", function()
    jump_git(-1)
  end, "Previous git change")

  map("a", function()
    add_entry(false)
  end, "Add file")
  map("A", function()
    add_entry(true)
  end, "Add directory")
  map("r", function()
    relocate("rename")
  end, "Rename")
  map("m", function()
    relocate("move")
  end, "Move")
  map("c", function()
    relocate("copy")
  end, "Copy")
  map("d", function()
    local entry = selected_entry()
    if not entry or entry.up then
      return
    end
    local label = entry.name .. (entry.directory and "/" or "")
    if vim.fn.confirm("Delete " .. label .. "?", "&Yes\n&No", 2) ~= 1 then
      return
    end
    fs.rm(entry.path, { recursive = true, force = true })
    clipboard[entry.path] = nil
    refresh_tree(sidebar)
    refresh_git(sidebar)
  end, "Delete")

  map("y", function()
    mark_clipboard("copy")
  end, "Mark for copy")
  map("x", function()
    mark_clipboard("cut")
  end, "Mark for cut")
  map("<C-r>", function()
    clipboard = {}
    refresh_clipboard()
  end, "Clear clipboard")
  map("p", function()
    if not next(clipboard) then
      return
    end
    local dest_dir = target_dir(sidebar, selected_entry())
    local items = clipboard
    clipboard = {}
    local last
    for src, action in pairs(items) do
      local dst = fs.joinpath(dest_dir, fs.basename(src))
      if not uv.fs_lstat(src) then
        vim.notify("Missing source: " .. src, vim.log.levels.WARN)
      elseif dst == src or vim.startswith(dst, src .. "/") or uv.fs_lstat(dst) then
        vim.notify("Cannot paste to: " .. dst, vim.log.levels.WARN)
      else
        if action == "cut" then
          assert(uv.fs_rename(src, dst))
          rename_buffers(src, dst)
        else
          copy_path(src, dst)
        end
        last = dst
      end
    end
    refresh_clipboard()
    if last then
      browse(sidebar.dir, last)
    end
  end, "Paste from clipboard")

  map("R", reload, "Refresh listing")
  map("H", function()
    sidebar.show_hidden = not sidebar.show_hidden
    reload()
  end, "Toggle hidden entries")
  map("?", function()
    local maps = vim.tbl_filter(function(m)
      return m.desc ~= nil
    end, api.nvim_buf_get_keymap(buf, "n"))
    table.sort(maps, function(a, b)
      return a.lhs < b.lhs
    end)
    local lines = vim.tbl_map(function(m)
      return string.format("%-14s %s", m.lhs, m.desc)
    end, maps)
    vim.lsp.util.open_floating_preview(lines, "text", { border = "rounded", focusable = false })
  end, "Show help")
  map("q", "<cmd>close<cr>", "Close file sidebar")
  return sidebar
end

function browse(dir, file)
  local tab = api.nvim_get_current_tabpage()
  local sidebar = sidebars[tab]
  local entries = scan(dir, sidebar and sidebar.show_hidden)
  if not entries then
    return
  end
  local origin = api.nvim_get_current_win()
  sidebar = sidebar or create_sidebar(tab, origin)
  if origin ~= sidebar.win then
    sidebar.origin = origin
  end
  sidebar.dir = dir
  sidebar.listings = { [dir] = entries }
  sidebar.dirty_dirs, sidebar.dirty_git = {}, false
  if file then
    reveal(sidebar, file)
  end
  api.nvim_set_current_win(sidebar.win)
  render(sidebar, file)
  refresh_git(sidebar)
end

local function refresh_current(ev)
  local sidebar = sidebars[api.nvim_get_current_tabpage()]
  if not sidebar then
    return
  end
  if ev.event == "BufWritePost" then
    local file = api.nvim_buf_get_name(ev.buf)
    if file ~= "" then
      refresh_tree(sidebar, { [fs.dirname(file)] = true })
    end
  else
    sidebar.dirty_dirs, sidebar.dirty_git = {}, false
    refresh_tree(sidebar)
  end
  refresh_git(sidebar)
end

local group = api.nvim_create_augroup("config.explorer", { clear = true })
api.nvim_create_autocmd({ "BufWritePost", "FocusGained", "TabEnter" }, {
  group = group,
  callback = refresh_current,
})
api.nvim_create_autocmd("User", {
  group = group,
  pattern = "LazyGitClosed",
  callback = refresh_current,
})

vim.keymap.set("n", "<leader>fe", function()
  browse(context())
end, { desc = "Files (cwd)" })
vim.keymap.set("n", "<leader>fE", function()
  local cwd, file = context()
  browse(project_dir(cwd, file), file)
end, { desc = "Files (git root)" })
vim.keymap.set("n", "<leader>f.", function()
  local cwd, file = context()
  browse(file and fs.dirname(file) or cwd, file)
end, { desc = "Files (current directory)" })

return M
