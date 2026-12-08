local root = require("config.explorer").root
local runtime = require("config.runtime")
local map = vim.keymap.set
local M = {}

local project, tracked
local ignore_direnv = "!**/.direnv/**"
local function list_files(argv)
  local cwd = root()
  local result = vim.system(argv, { cwd = cwd }):wait()
  if result.code ~= 0 and result.stderr ~= "" then
    vim.notify(vim.trim(result.stderr), vim.log.levels.ERROR)
  end
  return { cwd = cwd, paths = vim.split(result.stdout, "\0", { trimempty = true }) }
end

local function match_files(paths, query, completing)
  if query == "" then
    return paths
  end
  if not completing and vim.tbl_contains(paths, query) then
    return { query }
  end
  return vim.fn.matchfuzzy(paths, query)
end

function M.find_files(query, completing)
  project = project or list_files({ "rg", "--files", "-0", "--glob", ignore_direnv })
  local index = project
  if not completing then
    project = nil
  end
  if vim.startswith(query, "/") then
    if not completing and vim.fn.filereadable(query) == 1 then
      return { query }
    end
    query = vim.fs.relpath(index.cwd, query) or query
  end
  return vim.tbl_map(function(path)
    return vim.fs.joinpath(index.cwd, path)
  end, match_files(index.paths, query, completing))
end

local function git_files(query, completing)
  tracked = tracked or list_files({ "git", "ls-files", "-z", "--cached", "--deduplicate" })
  return match_files(tracked.paths, query, completing)
end

vim.api.nvim_create_autocmd("CmdlineEnter", {
  pattern = ":",
  callback = function()
    project, tracked = nil, nil
  end,
})
vim.o.findfunc = "v:lua.require'config.navigation'.find_files"
vim.api.nvim_create_user_command("GitFiles", function(args)
  local path = git_files(args.args, false)[1]
  local cwd = tracked.cwd
  tracked = nil
  if path then
    vim.cmd.edit({ args = { vim.fs.joinpath(cwd, path) }, magic = { file = false, bar = false } })
  end
end, {
  nargs = 1,
  complete = function(query)
    return git_files(query, true)
  end,
  desc = "Find a tracked file",
})

local grep_job
local function grep(cwd, query, title)
  local job
  job = vim.system(
    { "rg", "--json", "--smart-case", "--glob", ignore_direnv, "--", query },
    { cwd = cwd, text = true },
    vim.schedule_wrap(function(result)
      if grep_job ~= job then
        return
      end
      if result.code > 1 then
        vim.notify(vim.trim(result.stderr), vim.log.levels.ERROR)
        return
      end

      local items = {}
      for line in vim.gsplit(result.stdout, "\n", { trimempty = true }) do
        local event = vim.json.decode(line)
        if event.type == "match" then
          local match = event.data
          items[#items + 1] = {
            filename = vim.fs.joinpath(cwd, match.path.text or vim.base64.decode(match.path.bytes)),
            lnum = match.line_number,
            col = match.submatches[1].start + 1,
            text = vim.trim(match.lines.text or vim.base64.decode(match.lines.bytes)),
          }
        end
      end
      vim.fn.setqflist({}, " ", { title = title, items = items })
      if #items == 0 then
        vim.notify("No matches for " .. query)
      else
        vim.cmd.copen()
      end
    end)
  )
  grep_job = job
end

local fff
if runtime.has_packages and vim.uv.fs_stat(runtime.fff) then
  package.preload["nvim-web-devicons"] = function()
    return require("config.icons")
  end
  vim.g.fff = { lazy_sync = true, grep = { modes = { "regex", "plain", "fuzzy" } } }
  vim.api.nvim_create_autocmd("FileType", { pattern = "fff_input", command = "setlocal noautocomplete" })
  vim.cmd.packadd("fff.nvim")
  fff = require("fff")
end

local find_files = fff and function()
  fff.find_files({ cwd = root() })
end or ":find "
map("n", "<C-p>", find_files, { desc = "Find Project Files" })
map("n", "<leader>ff", find_files, { desc = "Find Project Files" })
map("n", "<leader>/", function()
  local cwd = root()
  if fff then
    fff.live_grep({ cwd = cwd })
  else
    vim.ui.input({ prompt = "Project grep: " }, function(query)
      if query and query ~= "" then
        grep(cwd, query, "Grep: " .. query)
      end
    end)
  end
end, { desc = "Grep Project" })
map("n", "<leader>sR", function()
  if not (fff and fff.resume()) then
    vim.cmd.copen()
  end
end, { desc = "Resume Search" })

map("n", "<leader>st", function()
  grep(
    root(),
    [[\b(FIX|FIXME|BUG|FIXIT|ISSUE|TODO|HACK|WARN|WARNING|XXX|PERF|OPTIM|PERFORMANCE|OPTIMIZE|NOTE|INFO|TEST|TESTING|PASSED|FAILED):]],
    "TODO comments"
  )
end, { desc = "Todo Comments" })

map("n", "<leader>ft", function()
  local dir = vim.fn.stdpath("config") .. "/templates"
  local templates = vim.fs.find(function()
    return true
  end, { path = dir, type = "file", limit = math.huge })
  vim.ui.select(templates, {
    prompt = "Insert template",
    format_item = function(path)
      return vim.fs.relpath(dir, path)
    end,
  }, function(path)
    if path then
      local content = vim.fn.readfile(path)
      local line = vim.api.nvim_win_get_cursor(0)[1]
      vim.api.nvim_buf_set_lines(0, line - 1, line - 1, false, content)
      vim.api.nvim_win_set_cursor(0, { line + #content - 1, 0 })
    end
  end)
end, { desc = "Insert Template" })

map("n", "<leader>:", "q:", { desc = "Command History" })
map("n", "<leader>fr", "<cmd>browse oldfiles<cr>", { desc = "Recent" })
map("n", "<leader>fb", ":buffer ", { desc = "Buffers" })
map("n", "<leader>fg", ":GitFiles ", { desc = "Search Git Files" })
map("n", "<leader>gc", "<cmd>LazyGit log<cr>", { desc = "Commits" })
map("n", "<leader>gs", "<cmd>LazyGit status<cr>", { desc = "Git Status" })
map("n", "<leader>sa", "<cmd>autocmd<cr>", { desc = "Auto Commands" })
map("n", "<leader>sb", "/", { desc = "Search Buffer" })
map("n", "<leader>sc", "q:", { desc = "Command History" })
map("n", "<leader>sC", ":", { desc = "Commands" })
map("n", "<leader>sD", vim.diagnostic.setqflist, { desc = "Workspace Diagnostics" })
map("n", "<leader>sh", ":help ", { desc = "Help Pages" })
map("n", "<leader>sH", "<cmd>highlight<cr>", { desc = "Highlight Groups" })
map("n", "<leader>sk", "<cmd>map<cr>", { desc = "Keymaps" })
map("n", "<leader>sM", ":Man ", { desc = "Man Pages" })
map("n", "<leader>sm", "<cmd>marks<cr>", { desc = "Marks" })
map("n", "<leader>so", ":set ", { desc = "Options" })
map("n", "<leader>fs", vim.lsp.buf.document_symbol, { desc = "Document Symbols" })
map("n", "<leader>be", "<leader>fb", { desc = "Buffers", remap = true })
map("n", "<leader>ge", "<leader>gs", { desc = "Git Status", remap = true })
map("n", "<leader>se", "<leader>fs", { desc = "Document Symbols", remap = true })
map("n", "<C-j>", vim.lsp.buf.references, { desc = "References" })
map("n", "<leader>sd", vim.diagnostic.setloclist, { desc = "Document Diagnostics" })

return M
