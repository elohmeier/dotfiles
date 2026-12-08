if require("config.runtime").has_packages then
  vim.cmd.packadd("gitsigns.nvim")

  require("gitsigns").setup({
    on_attach = function(bufnr)
      if vim.api.nvim_buf_get_name(bufnr):match("%.ipynb$") then
        return false
      end
    end,
  })

  vim.keymap.set("n", "<leader>ghb", "<cmd>Gitsigns blame_line<cr>", { desc = "Blame Line" })
  vim.keymap.set("n", "<leader>ghd", "<cmd>Gitsigns diffthis<cr>", { desc = "Diff This" })
  vim.keymap.set("n", "<leader>ghp", "<cmd>Gitsigns preview_hunk<cr>", { desc = "Preview Hunk" })
  vim.keymap.set("n", "<leader>ghR", "<cmd>Gitsigns reset_buffer<cr>", { desc = "Reset Buffer" })
  vim.keymap.set({ "n", "v" }, "<leader>ghr", ":Gitsigns reset_hunk<cr>", { desc = "Reset Hunk", silent = true })
  vim.keymap.set({ "n", "v" }, "<leader>ghs", ":Gitsigns stage_hunk<cr>", { desc = "Stage Hunk", silent = true })
  vim.keymap.set("n", "<leader>ghS", "<cmd>Gitsigns stage_buffer<cr>", { desc = "Stage Buffer" })
  vim.keymap.set("n", "<leader>ghu", "<cmd>Gitsigns undo_stage_hunk<cr>", { desc = "Undo Stage Hunk" })
end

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
      if code == 0 then
        vim.api.nvim_buf_delete(buf, { force = true })
      end
    end,
  })
  vim.cmd.startinsert()
end, { nargs = "?", desc = "Open LazyGit in a terminal tab" })
vim.keymap.set("n", "<leader>gg", "<cmd>LazyGit<cr>", { desc = "Open LazyGit" })
