package.preload["nvim-web-devicons"] = function()
  return require("config.icons")
end

for _, package in ipairs({ "plenary.nvim", "telescope.nvim" }) do
  vim.cmd.packadd(package)
end

vim.fn.mkdir(vim.fn.stdpath("data"), "p")

local root = require("config.explorer").root
local telescope = require("telescope")
local actions = require("telescope.actions")

telescope.setup({
  defaults = {
    mappings = { i = { ["<esc>"] = actions.close } },
    file_ignore_patterns = { "%.direnv/.*" },
  },
})

vim.api.nvim_create_autocmd("FileType", {
  group = vim.api.nvim_create_augroup("config.picker_completion", { clear = true }),
  pattern = { "TelescopePrompt", "fff_input" },
  command = "setlocal noautocomplete",
})

vim.keymap.set("n", "<leader>/", function()
  require("telescope.builtin").live_grep({ cwd = root() })
end, { desc = "Grep (git root)" })
vim.keymap.set("n", "<leader>:", "<cmd>Telescope command_history<cr>", { desc = "Command History" })
vim.keymap.set("n", "<leader>fr", "<cmd>Telescope oldfiles<cr>", { desc = "Recent" })
vim.keymap.set("n", "<leader>fb", "<cmd>Telescope buffers<cr>", { desc = "Buffers" })
vim.keymap.set("n", "<leader>fg", "<cmd>Telescope git_files<cr>", { desc = "Search git files" })
vim.keymap.set("n", "<leader>gc", "<cmd>Telescope git_commits<cr>", { desc = "Commits" })
vim.keymap.set("n", "<leader>gs", "<cmd>Telescope git_status<cr>", { desc = "Status" })
vim.keymap.set("n", "<leader>sa", "<cmd>Telescope autocommands<cr>", { desc = "Auto Commands" })
vim.keymap.set("n", "<leader>sb", "<cmd>Telescope current_buffer_fuzzy_find<cr>", { desc = "Buffer" })
vim.keymap.set("n", "<leader>sc", "<cmd>Telescope command_history<cr>", { desc = "Command History" })
vim.keymap.set("n", "<leader>sC", "<cmd>Telescope commands<cr>", { desc = "Commands" })
vim.keymap.set("n", "<leader>sD", "<cmd>Telescope diagnostics<cr>", { desc = "Workspace diagnostics" })
vim.keymap.set("n", "<leader>sh", "<cmd>Telescope help_tags<cr>", { desc = "Help pages" })
vim.keymap.set("n", "<leader>sH", "<cmd>Telescope highlights<cr>", { desc = "Search Highlight Groups" })
vim.keymap.set("n", "<leader>sk", "<cmd>Telescope keymaps<cr>", { desc = "Keymaps" })
vim.keymap.set("n", "<leader>sM", "<cmd>Telescope man_pages<cr>", { desc = "Man pages" })
vim.keymap.set("n", "<leader>sm", "<cmd>Telescope marks<cr>", { desc = "Jump to Mark" })
vim.keymap.set("n", "<leader>so", "<cmd>Telescope vim_options<cr>", { desc = "Options" })
vim.keymap.set("n", "<leader>sR", "<cmd>Telescope resume<cr>", { desc = "Resume" })
vim.keymap.set("n", "<leader>fs", "<cmd>Telescope lsp_document_symbols<cr>", { desc = "Document symbols" })
vim.keymap.set("n", "<leader>be", "<leader>fb", { desc = "Buffers", remap = true })
vim.keymap.set("n", "<leader>ge", "<leader>gs", { desc = "Git status", remap = true })
vim.keymap.set("n", "<leader>se", "<leader>fs", { desc = "Document symbols", remap = true })
vim.keymap.set("n", "<C-j>", "<cmd>Telescope lsp_references<cr>", { desc = "References" })
vim.keymap.set("n", "<leader>sd", "<cmd>Telescope diagnostics bufnr=0<cr>", { desc = "Document diagnostics" })
vim.keymap.set("n", "<leader>st", function()
  require("telescope.builtin").grep_string({
    cwd = root(),
    prompt_title = "TODO comments",
    search = [[\b(FIX|FIXME|BUG|FIXIT|ISSUE|TODO|HACK|WARN|WARNING|XXX|PERF|OPTIM|PERFORMANCE|OPTIMIZE|NOTE|INFO|TEST|TESTING|PASSED|FAILED):]],
    use_regex = true,
  })
end, { desc = "Todo (Telescope)" })

vim.keymap.set("n", "<leader>ft", function()
  require("telescope.builtin").find_files({
    prompt_title = "Templates",
    cwd = vim.fn.stdpath("config") .. "/templates",
    attach_mappings = function(_, map)
      map("i", "<CR>", function(prompt_bufnr)
        local selection = require("telescope.actions.state").get_selected_entry()
        require("telescope.actions").close(prompt_bufnr)
        if selection then
          local content = vim.fn.readfile(selection.path)
          local cursor = vim.api.nvim_win_get_cursor(0)
          local line = cursor[1]
          vim.api.nvim_buf_set_lines(0, line - 1, line - 1, false, content)
          vim.api.nvim_win_set_cursor(0, { line + #content - 1, 0 })
        end
      end)
      return true
    end,
  })
end, { desc = "Insert Template" })

local find_files = function()
  require("telescope.builtin").find_files({ cwd = root() })
end
local library = require("config.runtime").fff
if vim.uv.fs_stat(library) then
  vim.g.fff = { lazy_sync = true }
  vim.cmd.packadd("fff.nvim")
  find_files = require("fff").find_files
end
vim.keymap.set("n", "<C-p>", find_files, { desc = "Find Project Files" })
vim.keymap.set("n", "<leader>ff", find_files, { desc = "Find Project Files" })
