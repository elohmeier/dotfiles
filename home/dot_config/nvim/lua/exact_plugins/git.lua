require("config.git_diff")

vim.api.nvim_create_user_command("LazyGit", function(args)
  if vim.fn.executable("lazygit") == 0 then
    vim.notify("LazyGit is unavailable", vim.log.levels.WARN)
    return
  end
  local cwd = require("config.explorer").root()
  local command = { "lazygit" }
  if args.args ~= "" then
    command[2] = args.args
  end
  vim.cmd.tabnew()
  local buf = vim.api.nvim_get_current_buf()
  vim.fn.jobstart(command, {
    cwd = cwd,
    term = true,
    on_exit = function(_, code)
      if code == 0 and vim.api.nvim_buf_is_valid(buf) then
        vim.api.nvim_buf_delete(buf, { force = true })
      end
      vim.cmd.checktime()
      vim.api.nvim_exec_autocmds("User", { pattern = "LazyGitClosed" })
    end,
  })
  vim.cmd.startinsert()
end, { nargs = "?", desc = "Open LazyGit in a terminal tab" })
vim.keymap.set("n", "<leader>gg", "<cmd>LazyGit<cr>", { desc = "Open LazyGit" })
