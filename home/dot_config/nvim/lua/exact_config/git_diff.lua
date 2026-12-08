local api = vim.api
local namespace = api.nvim_create_namespace("config.git_diff")
local group = api.nvim_create_augroup("config.git_diff", { clear = true })
local buffers = {}

local function filename(buf)
  if api.nvim_buf_is_loaded(buf) and vim.bo[buf].buftype == "" and not vim.bo[buf].binary then
    local path = api.nvim_buf_get_name(buf)
    if path ~= "" and not path:match("%.ipynb$") then
      return path
    end
  end
end

local function git(path, args, stdin, callback)
  local command = { "git", "--no-optional-locks", "-C", vim.fs.dirname(path) }
  vim.system(vim.list_extend(command, args), { stdin = stdin }, vim.schedule_wrap(callback))
end

local function buffer_text(buf)
  local text = table.concat(api.nvim_buf_get_lines(buf, 0, -1, false), "\n")
  if vim.bo[buf].endofline and (text ~= "" or api.nvim_buf_call(buf, vim.fn.wordcount).bytes > 0) then
    return text .. "\n"
  end
  return text
end

local function hunk_lines(start, count)
  return math.max(1, start), math.max(1, start + math.max(count - 1, 0))
end

local function draw_signs(buf, index)
  api.nvim_buf_clear_namespace(buf, namespace, 0, -1)
  if index == nil then
    return
  end
  local hunks = vim.text.diff(index, buffer_text(buf), { result_type = "indices" })
  for _, hunk in ipairs(hunks) do
    local _, removed, start, added = unpack(hunk)
    local first, last = hunk_lines(start, added)
    local sign = added == 0 and { "-", "Removed" } or removed == 0 and { "+", "Added" } or { "~", "Changed" }
    for line = first, last do
      api.nvim_buf_set_extmark(buf, namespace, line - 1, 0, {
        sign_text = sign[1],
        sign_hl_group = sign[2],
        priority = 6,
      })
    end
  end
end

local function refresh(buf, ready)
  local path = filename(buf)
  if not path or vim.fn.executable("git") == 0 then
    if buffers[buf] and api.nvim_buf_is_loaded(buf) then
      draw_signs(buf)
    end
    buffers[buf] = nil
    if ready then
      ready()
    end
    return
  end

  local previous = buffers[buf]
  local state = { path = path, index = previous and previous.path == path and previous.index or nil }
  buffers[buf] = state
  git(path, { "show", ":./" .. vim.fs.basename(path) }, nil, function(result)
    if buffers[buf] ~= state or filename(buf) ~= path then
      return
    end
    local text = result.code == 0 and result.stdout or nil
    if text and not text:find("\0", 1, true) then
      state.index = vim.bo[buf].fileformat == "dos" and text:gsub("\r\n", "\n") or text
    else
      state.index = nil
    end
    draw_signs(buf, state.index)
    if ready then
      ready(state.index)
    end
  end)
end

api.nvim_create_autocmd({ "BufEnter", "BufFilePost", "BufWritePost", "FileChangedShellPost" }, {
  group = group,
  callback = function(ev)
    refresh(ev.buf)
  end,
})

local function refresh_visible()
  local seen = {}
  for _, win in ipairs(api.nvim_list_wins()) do
    local buf = api.nvim_win_get_buf(win)
    if not seen[buf] then
      seen[buf] = true
      refresh(buf)
    end
  end
end

api.nvim_create_autocmd({ "FocusGained", "VimResume" }, { group = group, callback = refresh_visible })
api.nvim_create_autocmd("User", { group = group, pattern = "LazyGitClosed", callback = refresh_visible })
api.nvim_create_autocmd("BufUnload", {
  group = group,
  callback = function(ev)
    buffers[ev.buf] = nil
  end,
})
api.nvim_create_autocmd({ "TextChanged", "TextChangedI", "TextChangedP" }, {
  group = group,
  callback = function(ev)
    local state = buffers[ev.buf]
    if not state or state.index == nil or state.queued then
      return
    end
    state.queued = true
    vim.defer_fn(function()
      if buffers[ev.buf] == state and filename(ev.buf) == state.path then
        state.queued = false
        draw_signs(ev.buf, state.index)
      end
    end, 100)
  end,
})

local function inspect_index(action)
  return function()
    local win = api.nvim_get_current_win()
    local buf = api.nvim_win_get_buf(win)
    refresh(buf, function(index)
      if api.nvim_get_current_win() ~= win or api.nvim_get_current_buf() ~= buf then
        return
      end
      if index == nil then
        vim.notify("No Git index version for this buffer")
        return
      end
      action(buf, win, index)
    end)
  end
end

local function preview(lines, syntax)
  vim.lsp.util.open_floating_preview(lines, syntax, { border = "rounded", focusable = false, max_height = 20 })
end

local function preview_hunk(buf, win, index)
  local row = api.nvim_win_get_cursor(win)[1]
  local patch = vim.text.diff(index, buffer_text(buf), { ctxlen = 0 })
  for _, hunk in ipairs(vim.split("\n" .. patch, "\n@@ ", { plain = true, trimempty = true })) do
    local start, count = hunk:match("^%-%d+,?%d* %+(%d+),?(%d*) @@")
    if start then
      local first, last = hunk_lines(tonumber(start), tonumber(count) or 1)
      if row >= first and row <= last then
        preview(vim.split("@@ " .. hunk:gsub("\n$", ""), "\n", { plain = true }), "diff")
        return
      end
    end
  end
  vim.notify("No Git hunk at the cursor")
end

local function diff_with_index(buf, win, index)
  if vim.wo[win].diff then
    return
  end
  local base = api.nvim_create_buf(false, true)
  local lines = vim.split(index:gsub("\n$", ""), "\n", { plain = true })
  api.nvim_buf_set_lines(base, 0, -1, false, lines)
  vim.bo[base].endofline = index:sub(-1) == "\n"
  vim.bo[base].syntax = vim.bo[buf].filetype
  vim.bo[base].bufhidden = "wipe"
  vim.bo[base].modifiable = false
  local other = api.nvim_open_win(base, false, { split = "left", win = win })
  vim.wo[other].winbar = "Git index"
  api.nvim_win_call(other, vim.cmd.diffthis)
  vim.cmd.diffthis()
  api.nvim_create_autocmd("WinClosed", {
    group = group,
    pattern = tostring(other),
    once = true,
    callback = vim.schedule_wrap(function()
      if api.nvim_win_is_valid(win) and api.nvim_win_get_buf(win) == buf then
        api.nvim_win_call(win, vim.cmd.diffoff)
      end
    end),
  })
end

local function blame_line()
  local win = api.nvim_get_current_win()
  local buf = api.nvim_win_get_buf(win)
  local path = filename(buf)
  if not path or vim.fn.executable("git") == 0 then
    return
  end
  local row = api.nvim_win_get_cursor(win)[1]
  local tick = api.nvim_buf_get_changedtick(buf)
  local args = { "blame", "--line-porcelain", "--contents", "-", "-L", row .. "," .. row, "--", vim.fs.basename(path) }
  local text = buffer_text(buf)
  if vim.bo[buf].fileformat == "dos" then
    text = text:gsub("\n", "\r\n")
  end
  git(path, args, text, function(result)
    if api.nvim_get_current_win() ~= win or api.nvim_get_current_buf() ~= buf or filename(buf) ~= path then
      return
    end
    if api.nvim_buf_get_changedtick(buf) ~= tick or api.nvim_win_get_cursor(win)[1] ~= row then
      return
    end
    local output = result.stdout
    local commit = output:match("^(%x+) ")
    if result.code ~= 0 or not commit then
      vim.notify("Git blame is unavailable for this line")
    elseif commit:match("^0+$") then
      preview({ "Uncommitted line" })
    else
      local author = output:match("\nauthor ([^\n]*)")
      local summary = output:match("\nsummary ([^\n]*)")
      preview({ commit:sub(1, 8) .. "  " .. author, summary })
    end
  end)
end

vim.keymap.set("n", "<leader>ghp", inspect_index(preview_hunk), { desc = "Preview Git Hunk" })
vim.keymap.set("n", "<leader>ghd", inspect_index(diff_with_index), { desc = "Diff Against Git Index" })
vim.keymap.set("n", "<leader>ghb", blame_line, { desc = "Git Blame Line" })
