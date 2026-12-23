local tool = "confluence-doc"
local cache_path = vim.fn.expand((vim.env.CONFLUENCE_CACHE_DIR or "~/.cache/confluence-doc") .. "/users.json")
local ns = vim.api.nvim_create_namespace("confluence.virt")
local bufnr = vim.api.nvim_get_current_buf()

vim.bo[bufnr].shiftwidth = 2
vim.bo[bufnr].tabstop = 2
vim.bo[bufnr].expandtab = true

local function load_user_cache()
  if vim.fn.filereadable(cache_path) ~= 1 then
    return {}
  end
  local ok, data = pcall(vim.json.decode, table.concat(vim.fn.readfile(cache_path), "\n"))
  return ok and type(data) == "table" and data or {}
end

local function refresh_annotations(buf)
  if not vim.api.nvim_buf_is_valid(buf) then
    return
  end
  vim.api.nvim_buf_clear_namespace(buf, ns, 0, -1)
  local users = load_user_cache()
  local lines = vim.api.nvim_buf_get_lines(buf, 0, -1, false)
  for idx, line in ipairs(lines) do
    local hints = {}
    for key in line:gmatch('ri:userkey="([^"]+)"') do
      local entry = users[key]
      if entry and entry.displayName then
        hints[#hints + 1] = "@" .. entry.displayName
      end
    end
    for jira_key in line:gmatch('<ac:parameter ac:name="key">([^<]+)</ac:parameter>') do
      hints[#hints + 1] = "[JIRA: " .. jira_key .. "]"
    end
    if #hints > 0 then
      vim.api.nvim_buf_set_extmark(buf, ns, idx - 1, 0, {
        virt_text = { { "  " .. table.concat(hints, "  "), "Comment" } },
        virt_text_pos = "eol",
      })
    end
  end
end

local group = vim.api.nvim_create_augroup("confluence.buf." .. bufnr, { clear = true })
vim.api.nvim_create_autocmd({ "BufEnter", "BufWritePost", "TextChanged" }, {
  group = group,
  buffer = bufnr,
  callback = function(ev)
    refresh_annotations(ev.buf)
  end,
})
refresh_annotations(bufnr)

local preview_job = nil
local function stop_preview()
  if preview_job then
    pcall(vim.fn.jobstop, preview_job)
    preview_job = nil
  end
end

vim.api.nvim_create_autocmd("BufUnload", {
  group = group,
  buffer = bufnr,
  callback = stop_preview,
})

local function show_scratch(title, lines, ft)
  vim.cmd("botright new")
  local scratch = vim.api.nvim_get_current_buf()
  vim.bo[scratch].buftype = "nofile"
  vim.bo[scratch].bufhidden = "wipe"
  vim.bo[scratch].swapfile = false
  vim.bo[scratch].filetype = ft or ""
  vim.api.nvim_buf_set_name(scratch, title)
  vim.api.nvim_buf_set_lines(scratch, 0, -1, false, lines)
  vim.bo[scratch].modifiable = false
end

local function run_tool(args, on_done)
  vim.system(vim.list_extend({ tool }, args), { text = true }, function(res)
    vim.schedule(function()
      on_done(res)
    end)
  end)
end

vim.api.nvim_buf_create_user_command(bufnr, "ConfluencePreview", function(opts)
  stop_preview()
  local file = vim.api.nvim_buf_get_name(bufnr)
  local cmd = { tool, "preview", file, "--watch" }
  if opts.bang then
    cmd[#cmd + 1] = "--offline"
  end
  preview_job = vim.fn.jobstart(cmd, {
    on_stdout = function(_, data)
      for _, line in ipairs(data) do
        if line ~= "" then
          vim.notify(line, vim.log.levels.INFO)
        end
      end
    end,
    on_stderr = function(_, data)
      for _, line in ipairs(data) do
        if line ~= "" then
          vim.notify(line, vim.log.levels.WARN)
        end
      end
    end,
  })
end, { desc = "Live-preview Confluence Storage XHTML (! for offline)", bang = true })

vim.api.nvim_buf_create_user_command(bufnr, "ConfluenceDiff", function()
  local file = vim.api.nvim_buf_get_name(bufnr)
  run_tool({ "diff", file }, function(res)
    if res.code ~= 0 then
      return vim.notify(res.stderr ~= "" and res.stderr or res.stdout, vim.log.levels.ERROR)
    end
    local out = vim.split(res.stdout, "\n", { trimempty = false })
    if res.stdout:match("^No differences") then
      return vim.notify(res.stdout:gsub("%s+$", ""), vim.log.levels.INFO)
    end
    show_scratch("confluence-diff://" .. vim.fn.fnamemodify(file, ":t"), out, "diff")
  end)
end, { desc = "Diff buffer against live Confluence page" })

vim.api.nvim_buf_create_user_command(bufnr, "ConfluenceValidate", function()
  local file = vim.api.nvim_buf_get_name(bufnr)
  run_tool({ "validate", file, "--against-live" }, function(res)
    local msg = (res.stdout .. "\n" .. res.stderr):gsub("^%s+", ""):gsub("%s+$", "")
    vim.notify(msg, res.code == 0 and vim.log.levels.INFO or vim.log.levels.ERROR)
  end)
end, { desc = "Validate Storage XHTML against Confluence export_view & live macros" })

vim.api.nvim_buf_create_user_command(bufnr, "ConfluencePushDraft", function()
  local file = vim.api.nvim_buf_get_name(bufnr)
  vim.cmd("silent write")
  local choice = vim.fn.confirm("Push " .. vim.fn.fnamemodify(file, ":t") .. " to Confluence?", "&Yes\n&No", 2)
  if choice ~= 1 then
    return
  end
  run_tool({ "push", file }, function(res)
    local msg = (res.stdout .. "\n" .. res.stderr):gsub("^%s+", ""):gsub("%s+$", "")
    vim.notify(msg, res.code == 0 and vim.log.levels.INFO or vim.log.levels.ERROR)
    if res.code == 0 then
      vim.cmd("checktime")
    end
  end)
end, { desc = "Push buffer to Confluence (draft for new, minorEdit for existing)" })

vim.b.undo_ftplugin = table.concat({
  vim.b.undo_ftplugin or "",
  "setlocal shiftwidth< tabstop< expandtab<",
  "delcommand -buffer ConfluencePreview",
  "delcommand -buffer ConfluenceDiff",
  "delcommand -buffer ConfluenceValidate",
  "delcommand -buffer ConfluencePushDraft",
}, "\n")
