local api = vim.api
local uv = vim.uv
local jupytext = vim.fn.exepath("jupytext")
if jupytext == "" then
  return
end

local function run(args, stdin)
  local argv = vim.list_extend({ jupytext, "--quiet" }, args)
  local result = vim.system(argv, { stdin = stdin, text = true }):wait()
  -- The CLI returns 1 after successfully printing paired paths.
  if result.code ~= 0 and not (args[1] == "--paired-paths" and result.code == 1 and result.stderr == "") then
    error("jupytext: " .. vim.trim(result.stderr), 0)
  end
  return result.stdout
end

local function paired(path)
  if not uv.fs_stat(path) then
    return false
  end
  local parsed, notebook = pcall(vim.json.decode, table.concat(vim.fn.readfile(path), "\n"))
  local metadata = parsed and type(notebook) == "table" and notebook.metadata
  return type(metadata) == "table" and type(metadata.jupytext) == "table" and metadata.jupytext.formats
end

local function signature(path)
  local stat = uv.fs_stat(path)
  return stat and ("%s:%s:%s:%s"):format(stat.ino, stat.mtime.sec, stat.mtime.nsec, stat.size) or ""
end

local function canonical(path)
  local dir = vim.fs.dirname(path)
  return uv.fs_realpath(path) or vim.fs.joinpath(uv.fs_realpath(dir) or dir, vim.fs.basename(path))
end

local function read(ev)
  local path = vim.fn.fnamemodify(ev.file, ":p")
  local _, _, error_name = uv.fs_stat(path)
  if error_name == "ENOENT" then
    vim.b[ev.buf].notebook_signature = ""
    vim.bo[ev.buf].filetype = "markdown"
    return
  end
  if paired(path) then
    run({ "--sync", path })
  end
  local text = run({ "--to", "md", "--output", "-", path })
  local lines = vim.split(text, "\n")
  if lines[#lines] == "" then
    table.remove(lines)
  end
  api.nvim_buf_set_lines(ev.buf, 0, -1, false, lines)
  vim.b[ev.buf].notebook_signature = signature(path)
  vim.bo[ev.buf].autoread = true
  vim.bo[ev.buf].modified = false
  vim.bo[ev.buf].filetype = "markdown"
  api.nvim_exec_autocmds("BufReadPost", { buffer = ev.buf, modeline = false })
end

local function write(ev)
  local path = vim.fn.fnamemodify(ev.file, ":p")
  local original = uv.fs_stat(path)
  local before = signature(path)
  local actual = canonical(path)
  local name = api.nvim_buf_get_name(ev.buf)
  local same_file = name ~= "" and canonical(name) == actual
  if same_file and vim.b[ev.buf].notebook_signature and vim.b[ev.buf].notebook_signature ~= before then
    error("Notebook changed on disk. Reload it before saving.", 0)
  end

  api.nvim_exec_autocmds("BufWritePre", { buffer = ev.buf, modeline = false })
  local text = table.concat(api.nvim_buf_get_lines(ev.buf, 0, -1, false), "\n") .. "\n"
  local dir = assert(uv.fs_mkdtemp(vim.fs.joinpath(vim.fs.dirname(actual), ".nvim-jupytext-XXXXXX")))
  local target = vim.fs.joinpath(dir, vim.fs.basename(actual))
  local success, message = pcall(function()
    if original then
      assert(uv.fs_copyfile(path, target))
    end
    run({ "--from", "md", "--to", "ipynb", "--update", "--output", target, "-" }, text)
    if original then
      assert(uv.fs_chmod(target, bit.band(original.mode, 511)))
    end
    if signature(path) ~= before then
      error("Notebook changed on disk while saving.", 0)
    end
    assert(uv.fs_rename(target, actual))
  end)
  vim.fn.delete(dir, "rf")
  if not success then
    error(message, 0)
  end

  if paired(path) then
    local synced, err = pcall(run, { "--sync", path })
    if not synced then
      vim.notify(err, vim.log.levels.WARN)
    end
  end
  if same_file then
    vim.b[ev.buf].notebook_signature = signature(path)
    vim.bo[ev.buf].modified = false
  end
  api.nvim_exec_autocmds("BufWritePost", { buffer = ev.buf, modeline = false })
end

local group = api.nvim_create_augroup("config.notebook", { clear = true })
api.nvim_create_autocmd("BufReadCmd", { group = group, pattern = "*.ipynb", callback = read })
api.nvim_create_autocmd("BufWriteCmd", { group = group, pattern = "*.ipynb", callback = write })
api.nvim_create_autocmd({ "BufReadPre", "BufWritePost" }, {
  group = group,
  pattern = { "*.md", "*.py", "*.jl", "*.R", "*.Rmd", "*.qmd" },
  callback = function(ev)
    local file = vim.fn.fnamemodify(ev.file, ":p")
    local notebook = vim.fn.fnamemodify(file, ":r") .. ".ipynb"
    if paired(notebook) then
      local paths = vim.split(run({ "--paired-paths", notebook }), "\n", { trimempty = true })
      if vim.tbl_contains(paths, file) then
        run({ "--sync", notebook })
        vim.bo[ev.buf].autoread = true
        vim.b[ev.buf].notebook_paired = true
      end
    end
  end,
})
api.nvim_create_autocmd({ "CursorHold", "FocusGained" }, {
  group = group,
  callback = function(ev)
    if vim.b[ev.buf].notebook_signature or vim.b[ev.buf].notebook_paired then
      vim.cmd.checktime({ count = ev.buf })
    end
  end,
})
