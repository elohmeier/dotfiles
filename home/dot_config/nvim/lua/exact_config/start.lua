local api = vim.api
local M = {}
local group = api.nvim_create_augroup("config.start", { clear = true })
local namespace = api.nvim_create_namespace("config.start")
local startup_buf
local read_stdin = false

local function guide()
  local lines = {}
  local function row(keys, description)
    lines[#lines + 1] = {
      { ("    %-23s"):format(keys), "Special" },
      { description, "Normal" },
    }
  end
  local function mapping(keys, lhs, description)
    local map = vim.fn.maparg(lhs, "n", false, true)
    if map.desc then
      row(keys, description or map.desc)
    end
  end

  lines[#lines + 1] = { { "    Open or resume", "Title" } }
  mapping("Ctrl-P / Space f f", "<C-p>")
  mapping("Space /", "<leader>/")
  mapping("Space f E", "<leader>fE", "Browse Project Files")
  mapping("Space f r", "<leader>fr", "Recent Files")
  mapping("Space S l", "<leader>Sl")
  row("i", "Start Typing")

  lines[#lines + 1] = {}
  lines[#lines + 1] = { { "    While editing", "Title" } }
  row("Ctrl-K / Ctrl-J", "Definition / References")
  row("[d / ]d", "Previous / Next Diagnostic")
  if vim.fn.executable("lazygit") == 1 then
    mapping("Space g g", "<leader>gg")
  end
  mapping("Space s k", "<leader>sk", "List Keymaps")
  return lines
end

api.nvim_create_autocmd("StdinReadPre", {
  group = group,
  once = true,
  callback = function()
    read_stdin = true
  end,
})

api.nvim_create_autocmd("VimEnter", {
  group = group,
  once = true,
  callback = function()
    local buf = api.nvim_get_current_buf()
    if
      read_stdin
      or #api.nvim_list_uis() == 0
      or vim.fn.argc(-1) ~= 0
      or vim.v.this_session ~= ""
      or #api.nvim_list_wins() ~= 1
      or vim.bo[buf].buftype ~= ""
      or not vim.bo[buf].modifiable
      or vim.bo[buf].modified
      or api.nvim_buf_get_name(buf) ~= ""
      or api.nvim_buf_line_count(buf) ~= 1
      or vim.fn.getline(1) ~= ""
    then
      return
    end

    api.nvim_buf_set_extmark(buf, namespace, 0, 0, { virt_lines = guide(), virt_lines_leftcol = true })
    startup_buf = buf
    local changedtick = api.nvim_buf_get_changedtick(buf)
    api.nvim_create_autocmd({ "BufFilePost", "BufHidden", "BufNewFile", "BufReadPre", "InsertEnter", "TextChanged" }, {
      group = group,
      buffer = buf,
      callback = function(event)
        if event.event == "TextChanged" and api.nvim_buf_get_changedtick(buf) == changedtick then
          return
        end
        api.nvim_buf_clear_namespace(buf, namespace, 0, -1)
        api.nvim_clear_autocmds({ group = group, buffer = buf })
        startup_buf = nil
      end,
    })
  end,
})

function M.is_idle()
  return startup_buf == api.nvim_get_current_buf()
    and not vim.bo.modified
    and vim.v.this_session == ""
    and #api.nvim_list_wins() == 1
end

return M
