local api, fs, uv = vim.api, vim.fs, vim.uv
local icons = require("config.icons")
local M = {}
local sidebars = {}
local git_namespace = api.nvim_create_namespace("config.explorer.git")
local hidden_names = {
  __pycache__ = true,
  ["dprint.json"] = true,
  ["dump.rdb"] = true,
  node_modules = true,
  ["uv.lock"] = true,
  vendor = true,
}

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

local function refresh_git(sidebar)
  local root = git_root(sidebar.dir)
  if root ~= sidebar.git_root then
    sidebar.git_root, sidebar.git_status = root, {}
    highlight_git(sidebar)
  end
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

local function scan(dir, show_hidden)
  local handle, err = uv.fs_scandir(dir)
  if not handle then
    vim.notify(err, vim.log.levels.WARN)
    return
  end

  local entries = {}
  for name, kind in uv.fs_scandir_next, handle do
    if show_hidden or (not hidden_names[name] and not vim.startswith(name, ".") and not vim.endswith(name, ".dvc")) then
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

local function render(sidebar, selected)
  local row = 1
  local lines, entries = {}, {}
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
  local title = vim.fn.strtrans(vim.fn.fnamemodify(dir, ":~")):gsub("%%", "%%%%")
  vim.wo[sidebar.win].winbar = title
  api.nvim_win_set_cursor(sidebar.win, { row, 0 })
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

  local sidebar = { buf = buf, win = win, origin = origin, expanded = {}, git_status = {} }
  sidebars[tab] = sidebar
  api.nvim_create_autocmd("BufWipeout", {
    buffer = buf,
    once = true,
    callback = function()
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

  local function open()
    local entry = selected_entry()
    if not entry then
      return
    end
    if entry.up then
      browse(entry.path, sidebar.dir)
      return
    end
    if entry.directory then
      sidebar.expanded[entry.path] = not sidebar.expanded[entry.path] or nil
      render(sidebar, entry.path)
      return
    end

    local editor = editing_window(sidebar)
      or api.nvim_open_win(api.nvim_create_buf(true, false), false, { split = "right", win = win })
    api.nvim_set_current_win(editor)
    vim.cmd.edit({ args = { entry.path }, magic = { file = false, bar = false } })
  end

  vim.keymap.set("n", "<CR>", open, { buffer = buf, desc = "Open file or toggle folder" })
  vim.keymap.set({ "n", "i" }, "<2-LeftMouse>", function()
    local pos = vim.fn.getmousepos()
    if pos.winid == win and pos.line > 0 and vim.fn.screenpos(win, pos.line, 1).row == pos.screenrow then
      vim.cmd.stopinsert()
      api.nvim_win_set_cursor(win, { pos.line, 0 })
      open()
    end
  end, { buffer = buf, desc = "Open file or toggle folder" })

  vim.keymap.set("n", ".", function()
    local entry = selected_entry()
    if entry and entry.directory then
      browse(entry.path)
    end
  end, { buffer = buf, desc = "Set tree root to folder" })
  vim.keymap.set("n", "<BS>", function()
    browse(fs.dirname(sidebar.dir), sidebar.dir)
  end, { buffer = buf, desc = "Parent directory" })
  vim.keymap.set("n", "R", reload, { buffer = buf, desc = "Refresh listing" })
  vim.keymap.set("n", "H", function()
    sidebar.show_hidden = not sidebar.show_hidden
    reload()
  end, { buffer = buf, desc = "Toggle hidden entries" })
  vim.keymap.set("n", "q", "<cmd>close<cr>", { buffer = buf, desc = "Close file sidebar" })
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
  if file then
    reveal(sidebar, file)
  end
  api.nvim_set_current_win(sidebar.win)
  render(sidebar, file)
  refresh_git(sidebar)
end

local function refresh_current_git()
  local sidebar = sidebars[api.nvim_get_current_tabpage()]
  if sidebar then
    refresh_git(sidebar)
  end
end

local group = api.nvim_create_augroup("config.explorer", { clear = true })
api.nvim_create_autocmd({ "BufWritePost", "FocusGained", "TabEnter" }, {
  group = group,
  callback = refresh_current_git,
})
api.nvim_create_autocmd("User", {
  group = group,
  pattern = "LazyGitClosed",
  callback = refresh_current_git,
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
